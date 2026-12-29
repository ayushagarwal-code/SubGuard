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
# UIAutomator can take a few seconds to activate Chromium's accessibility tree.
# A resumed Activity is not proof that the WebView rendered. Wait for actual
# WebView nodes with labels, retaining the visible screen before any assertion.
launch() {
  local phase="$1" component deadline attempt=0 ready=false xml png
  xml="$DIAG/$phase-ui.xml"
  png="$DIAG/$phase-screen.png"
  component="$(adb shell cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "$PACKAGE" | tr -d '\r' | tail -1)"
  [[ "$component" == "$PACKAGE/"* ]] || { echo "Missing launcher: $component"; return 1; }
  adb shell am start -W -n "$component" | tee "$DIAG/$phase-activity.txt"
  grep -q 'Status: ok' "$DIAG/$phase-activity.txt"
  deadline=$((SECONDS + 45))
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    adb shell pidof "$PACKAGE" | grep -Eq '[0-9]' || { echo 'Application process exited'; return 1; }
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
    # Require the actual app title/version and a visible dashboard/navigation control.
    # Catch blank WebViews and stale service-worker shells after APK upgrades.
    brand = package.rsplit('.', 1)[-1]
    brand_ok = any(brand in label.casefold() for label in labels)
    version_ok = any(re.search(r'(?<![0-9.])v?' + re.escape(version) + r'(?![0-9.])', label) for label in labels)
    meaningful_markers = ["overview", "renewals", "import", "currency filter", "ledger"]
    meaningful_ok = any(marker in label.casefold() for label in labels for marker in meaningful_markers)
    screenshot_ok = pathlib.Path(png_path).read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    print(f'UI readiness: WebViews={len(views)} descendant labels={len(labels)} brand={brand_ok} version={version_ok} content={meaningful_ok} screenshot={screenshot_ok}')
    assert views and labels and brand_ok and version_ok and meaningful_ok and screenshot_ok, 'WebView not yet displaying expected app content/version'
except (OSError, ET.ParseError, AssertionError) as exc:
    print(str(exc))
    sys.exit(1)
PYUI
      then
        ready=true
        break
      fi
    fi
    sleep 2
  done
  if [[ "$ready" != 'true' ]]; then
    echo "Blank/unlabeled/stale native WebView after bounded readiness wait ($phase)"
    capture_logs
    return 1
  fi
  timeout 8s adb exec-out screencap -p > "$png.ready.tmp" && test -s "$png.ready.tmp" && mv "$png.ready.tmp" "$png" || true
  adb shell dumpsys activity activities | grep -E '(topResumedActivity|mResumedActivity)' | grep -F "$PACKAGE"
  if adb logcat -b crash -d | grep -F "Process: $PACKAGE,"; then return 1; fi
  echo "Visible $phase app UI and version verified after $attempt accessibility probe(s)."
}
adb logcat -b crash -c
adb install -g "$APK"
launch fresh
adb shell svc wifi disable
adb shell svc data disable
adb shell am force-stop "$PACKAGE"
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
  adb shell am force-stop "$PACKAGE"
  adb shell svc wifi disable
  adb shell svc data disable
  adb install -r -g "$APK"
  launch upgrade
  echo 'In-place installation over the latest released APK passed (signing and version ordering).'
fi
