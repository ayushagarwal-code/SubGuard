#!/usr/bin/env bash
# Run the exact signed release candidate on a stock API 34 emulator; verify upgrade and offline relaunch.
set -euo pipefail
APK="$1"; EXPECTED_PACKAGE="$2"; SIGN_REQUIRED="$3"; EXPECTED_VERSION="$4"
AAPT="$(find "$ANDROID_HOME/build-tools" -name aapt | sort -V | tail -1)"
APKSIGNER="$(find "$ANDROID_HOME/build-tools" -name apksigner | sort -V | tail -1)"
[[ -x "$AAPT" && -x "$APKSIGNER" && -f "$APK" ]]
BADGING="$($AAPT dump badging "$APK")"
PACKAGE="$(sed -n "s/^package: name='\([^']*\)'.*/\1/p" <<< "$BADGING")"
VERSION="$(sed -n "s/^package: .*versionName='\([^']*\)'.*/\1/p" <<< "$BADGING")"
[[ "$PACKAGE" == "$EXPECTED_PACKAGE" && "$VERSION" == "$EXPECTED_VERSION" ]] || { echo "Package/version mismatch: $PACKAGE $VERSION"; exit 1; }
CERT="$($APKSIGNER verify --print-certs "$APK")"
if [[ "$SIGN_REQUIRED" == 'true' ]] && grep -qi 'CN=Android Debug' <<< "$CERT"; then
  echo 'Refusing debug-signed release candidate'; exit 1
fi
[[ -e /dev/kvm ]] || { echo 'Hardware KVM is unavailable'; exit 1; }
sudo chmod a+rw /dev/kvm
# sdkmanager may close stdin when finished; do not use a pipe that fails on SIGPIPE.
sdkmanager 'emulator' 'system-images;android-34;google_apis;x86_64'
# Pin all current and legacy SDK preference paths to one disposable directory.
export ANDROID_SDK_HOME="$RUNNER_TEMP/jarvis-android"
export ANDROID_USER_HOME="$ANDROID_SDK_HOME/.android"
export ANDROID_EMULATOR_HOME="$ANDROID_USER_HOME"
export ANDROID_AVD_HOME="$ANDROID_EMULATOR_HOME/avd"
mkdir -p "$ANDROID_AVD_HOME"
AVD_DIR="$ANDROID_AVD_HOME/jarvis-qa.avd"
printf 'no\n' | avdmanager create avd --force --name jarvis-qa --package 'system-images;android-34;google_apis;x86_64' --path "$AVD_DIR"
# Some avdmanager builds put the locator file under a different user-home path.
# Use the actual generated config to create its deterministic locator if absent.
test -s "$AVD_DIR/config.ini"
if [[ ! -s "$ANDROID_AVD_HOME/jarvis-qa.ini" ]]; then
  printf 'avd.ini.encoding=UTF-8\npath=%s\ntarget=android-34\n' "$AVD_DIR" > "$ANDROID_AVD_HOME/jarvis-qa.ini"
fi
EMULATOR="$ANDROID_HOME/emulator/emulator"
"$EMULATOR" -list-avds | grep -Fx jarvis-qa
"$EMULATOR" -avd jarvis-qa -no-window -no-audio -gpu swiftshader_indirect -no-boot-anim -no-snapshot -no-metrics > "$RUNNER_TEMP/emulator.log" 2>&1 &
EMULATOR_PID=$!
# Synthetic emulator-only diagnostics; no host environment or signing material.
DIAG="$RUNNER_TEMP/jarvis-android-diag"
mkdir -p "$DIAG"
capture_logs() {
  local process_id
  process_id="$(adb shell pidof -s "$PACKAGE" 2>/dev/null | tr -d '\r' || true)"
  if [[ "$process_id" =~ ^[0-9]+$ ]]; then
    timeout 10s adb logcat -d --pid="$process_id" -t 400 -s chromium:V Capacitor:V AndroidRuntime:V WebViewFactory:V > "$DIAG/app-webview.log" 2>&1 || true
  fi
  timeout 10s adb logcat -b crash -d -t 200 > "$DIAG/emulator-crash.log" 2>&1 || true
  timeout 10s adb shell dumpsys activity exit-info "$PACKAGE" > "$DIAG/app-exit-info.log" 2>&1 || true
  timeout 10s adb logcat -b events -d -t 500 | grep -F "$PACKAGE" > "$DIAG/app-process-events.log" || true
}
cleanup() {
  local code=$?
  if [[ "$code" != 0 ]]; then capture_logs; fi
  adb emu kill >/dev/null 2>&1 || true
  kill "$EMULATOR_PID" 2>/dev/null || true
  return "$code"
}
trap cleanup EXIT
for _ in $(seq 1 180); do
  if [[ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == '1' ]]; then break; fi
  kill -0 "$EMULATOR_PID" || { tail -100 "$RUNNER_TEMP/emulator.log"; exit 1; }
  sleep 2
done
[[ "$(adb shell getprop sys.boot_completed | tr -d '\r')" == '1' ]]
adb shell input keyevent 82
adb shell settings put global window_animation_scale 0
adb shell settings put global transition_animation_scale 0
adb shell settings put global animator_duration_scale 0
# Android's force-stop / install-replacement broadcasts may tear down a newly
# started process if launch races the previous lifecycle. Wait for the old
# process to remain stopped before launching; this never clears user data.
settle_stopped() {
  adb shell am force-stop "$PACKAGE"
  local finish=$((SECONDS + 25)) absent=0
  while (( SECONDS < finish )); do
    if adb shell pidof "$PACKAGE" 2>/dev/null | grep -Eq '[0-9]'; then
      absent=0
    else
      absent=$((absent + 1))
      if (( absent >= 4 )); then return 0; fi
    fi
    sleep 2
  done
  echo "Android package did not settle into a stopped state"
  capture_logs
  return 1
}
# UIAutomator can take a few seconds to activate Chromium's accessibility tree.
# A resumed Activity is not proof that the WebView rendered. Wait for actual
# WebView nodes with labels, retaining the visible screen before any assertion.
launch_once() {
  local phase="$1" component deadline attempt=0 ready=false xml png
  LAUNCH_PID=""
  local stable_count=0 ready_pid="" app_pid="" after_pid=""
  xml="$DIAG/$phase-ui.xml"
  png="$DIAG/$phase-screen.png"
  component="$(adb shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "$PACKAGE" | tr -d '\r' | tail -1)"
  [[ "$component" == "$PACKAGE/"* ]] || { echo "Missing launcher: $component"; return 1; }
  adb shell am start -W -n "$component" | tee "$DIAG/$phase-activity.txt" || return 1
  grep -q 'Status: ok' "$DIAG/$phase-activity.txt" || return 1
  LAUNCH_PID="$(adb shell pidof -s "$PACKAGE" | tr -d '\r' || true)"
  [[ "$LAUNCH_PID" =~ ^[0-9]+$ ]] || return 1
  deadline=$((SECONDS + 60))
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    app_pid="$(adb shell pidof -s "$PACKAGE" | tr -d '\r' || true)"
    [[ "$app_pid" == "$LAUNCH_PID" ]] || { echo "Application process exited during $phase"; capture_logs; return 1; }
    if adb logcat -b crash -d | grep -F "Process: $PACKAGE,"; then return 1; fi
    # Record screenshot first so a failed/empty accessibility dump is diagnosable.
    if timeout 8s adb exec-out screencap -p > "$png.tmp" && test -s "$png.tmp"; then
      mv "$png.tmp" "$png"
      if [[ "$attempt" == 1 ]]; then cp "$png" "$DIAG/$phase-first-screen.png"; fi
    fi
    adb shell rm -f /sdcard/jarvis-ui.xml >/dev/null 2>&1 || true
    if timeout 12s adb shell uiautomator dump /sdcard/jarvis-ui.xml >/dev/null 2>&1 &&
       timeout 8s adb pull /sdcard/jarvis-ui.xml "$xml.tmp" >/dev/null 2>&1 &&
       test -s "$xml.tmp"; then
      mv "$xml.tmp" "$xml"
      if [[ "$attempt" == 1 ]]; then cp "$xml" "$DIAG/$phase-first-ui.xml"; fi
      if python3 - "$xml" "$png" "$PACKAGE" "$EXPECTED_VERSION" <<'PYUI'
import pathlib, re, sys, xml.etree.ElementTree as ET
xml_path, png_path, package, version = sys.argv[1:]
try:
    root = ET.parse(xml_path).getroot()
    views = [n for n in root.iter('node')
             if n.get('package') == package and n.get('class') == 'android.webkit.WebView']
    content = [n for view in views for n in view.iter('node')
               if n is not view and n.get('package') == package]
    labels = [(n.get('text') or n.get('content-desc') or '').strip()
              for n in content]
    labels = [label for label in labels if label]
    # The branded top bar and real app controls must render. Catch stale
    # service-worker shells and partially initialized screens after upgrades.
    brand = package.rsplit('.', 1)[-1]
    brand_ok = any(brand in label.casefold() for label in labels)
    version_ok = any(re.search(r'(?<![0-9.])v?' + re.escape(version) + r'(?![0-9.])', label) for label in labels)
    workflow_markers = ["overview", "renewals", "import", "currency filter", "ledger"]
    content_ok = any(marker in label.casefold() for marker in workflow_markers for label in labels)
    screenshot_ok = pathlib.Path(png_path).read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    print(f'UI readiness: WebViews={len(views)} descendant labels={len(labels)} brand={brand_ok} version={version_ok} content={content_ok} screenshot={screenshot_ok}')
    assert views and labels and brand_ok and version_ok and content_ok and screenshot_ok, 'WebView not yet displaying expected app content/version'
except (OSError, ET.ParseError, AssertionError) as exc:
    print(str(exc))
    sys.exit(1)
PYUI
      then
        # Avoid accepting an accessibility tree left behind as the process exits
        # or the launcher is taking foreground. The same app process must stay
        # alive and foreground for two consecutive successful UI probes.
        timeout 8s adb exec-out screencap -p > "$png.ready.tmp" &&
          test -s "$png.ready.tmp" && mv "$png.ready.tmp" "$png" || true
        after_pid="$(adb shell pidof -s "$PACKAGE" | tr -d '\r' || true)"
        timeout 10s adb shell dumpsys activity activities > "$DIAG/$phase-focus.log" 2>&1 || true
        if [[ "$after_pid" == "$app_pid" ]] &&
           grep -E '(topResumedActivity|mResumedActivity)' "$DIAG/$phase-focus.log" | grep -F "$PACKAGE"; then
          if [[ "$ready_pid" == "$app_pid" ]]; then
            stable_count=$((stable_count + 1))
          else
            ready_pid="$app_pid"
            stable_count=1
          fi
          if (( stable_count >= 2 )); then
            ready=true
            break
          fi
        else
          echo "Application foreground not stable during $phase readiness probe."
          stable_count=0
          ready_pid=""
        fi
      else
        stable_count=0
        ready_pid=""
      fi
    else
      stable_count=0
      ready_pid=""
    fi
    sleep 2
  done
  if [[ "$ready" != 'true' ]]; then
    echo "Blank/unlabeled/stale or not stably foreground native WebView after bounded readiness wait ($phase)"
    capture_logs
    return 1
  fi
  # The retained screenshot and focus log are from the final successful probe.
  timeout 8s adb exec-out screencap -p > "$DIAG/$phase-stable-screen.png" || return 1
  python3 -c 'import pathlib,sys; assert pathlib.Path(sys.argv[1]).read_bytes().startswith(bytes.fromhex("89504e470d0a1a0a")), "Stable foreground screenshot is not a PNG"' "$DIAG/$phase-stable-screen.png" || return 1
  [[ "$(adb shell pidof -s "$PACKAGE" | tr -d '\r')" == "$ready_pid" ]] || return 1
  adb shell dumpsys activity activities | grep -E '(topResumedActivity|mResumedActivity)' | grep -F "$PACKAGE" || return 1
  if adb logcat -b crash -d | grep -F "Process: $PACKAGE,"; then return 1; fi
  echo "Visible $phase app UI and version verified after $attempt accessibility probe(s)."
}
# The Google APIs emulator may kill the app when its system FontsProvider dies.
# Retry exactly once only when exit-info proves that external dependency killed
# the exact launched PID. Unknown exits or app crashes still fail immediately.
launch() {
  local phase="$1" exit_info="$DIAG/$1-font-provider-exit.log"
  if launch_once "$phase"; then return 0; fi
  [[ "${LAUNCH_PID:-}" =~ ^[0-9]+$ ]] || return 1
  if adb logcat -b crash -d | grep -F "Process: $PACKAGE,"; then return 1; fi
  timeout 10s adb shell dumpsys activity exit-info "$PACKAGE" > "$exit_info" || return 1
  if ! python3 - "$exit_info" "$PACKAGE" "$LAUNCH_PID" <<'PYEXIT'
import pathlib, re, sys
path, package, pid = sys.argv[1:]
records = re.split(r'ApplicationExitInfo #\d+:', pathlib.Path(path).read_text(errors='replace'))
match = any(re.search(r'\bpid=' + re.escape(pid) + r'\b', record)
            and re.search(r'\bprocess=' + re.escape(package) + r'\s+reason=12 \(DEPENDENCY DIED\)', record)
            and 'depends on provider com.google.android.gms/.fonts.provider.FontsProvider in dying proc com.google.android.gms.persistent' in record
            for record in records[1:])
sys.exit(0 if match else 1)
PYEXIT
  then return 1; fi
  echo "Confirmed emulator FontsProvider dependency death during $phase; one clean cold relaunch allowed."
  settle_stopped || return 1
  # The second launch must independently pass both stable foreground probes.
  launch_once "$phase-font-provider-recovery"
}
adb logcat -b crash -c
adb install -g "$APK"
settle_stopped
launch fresh
adb shell svc wifi disable
adb shell svc data disable
settle_stopped
launch offline
echo 'Fresh install, launcher activity, and offline restart passed.'
if [[ "$SIGN_REQUIRED" == 'true' ]]; then
  # The fresh candidate is removed before installing the previously published APK.
  PREVIOUS="$RUNNER_TEMP/previous-apk"
  mkdir -p "$PREVIOUS"
  gh release download --repo "$GITHUB_REPOSITORY" --pattern '*-android.apk' --dir "$PREVIOUS"
  mapfile -t prior < <(find "$PREVIOUS" -name '*.apk' -type f)
  [[ "${#prior[@]}" == '1' ]] || { echo 'Expected exactly one prior signed APK'; exit 1; }
  adb uninstall "$PACKAGE"
  adb shell svc wifi enable
  adb shell svc data enable
  adb install -g "${prior[0]}"
  # Let the previous signed version initialize its genuine WebView/local
  # state, including any legacy service worker, before in-place upgrade.
  prior_component="$(adb shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "$PACKAGE" | tr -d '\r' | tail -1)"
  [[ "$prior_component" == "$PACKAGE/"* ]]
  adb shell am start -W -n "$prior_component" | tee "$DIAG/previous-activity.txt"
  grep -q 'Status: ok' "$DIAG/previous-activity.txt"
  sleep 10
  adb shell svc wifi disable
  adb shell svc data disable
  settle_stopped
  adb install -r -g "$APK"
  # Package replacement can dispatch asynchronous process-stop broadcasts after adb install returns.
  # Let the package manager settle before the one cold launch; never retry a process crash.
  settle_stopped
  adb shell dumpsys package "$PACKAGE" | grep -F "versionName=$EXPECTED_VERSION"
  if adb shell pidof "$PACKAGE" | grep -Eq '[0-9]'; then
    echo "Application did not stop cleanly after upgrade"; exit 1
  fi
  launch upgrade
  echo 'In-place installation over the latest released APK passed (signing and version ordering).'
fi
