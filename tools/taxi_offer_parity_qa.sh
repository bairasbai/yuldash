#!/usr/bin/env bash
set -euo pipefail
test "$(adb shell getprop ro.build.version.sdk | tr -d '\r')" = 34
test "$(adb shell getprop sys.boot_completed | tr -d '\r')" = 1
# API requests in the fixture resolve to the guest's loopback only. Do not
# provision an account, a map key, Google services or an ADB port forward.
shopt -s nullglob
app=(android/app/build/outputs/apk/debug/*.apk)
test_apk=(android/app/build/outputs/apk/androidTest/debug/*.apk)
(( ${#app[@]} == 1 && ${#test_apk[@]} == 1 ))
adb install "${app[0]}"
adb install "${test_apk[0]}"
result="$(mktemp)"
trap 'rm -f "$result"' EXIT
timeout 240 adb shell am instrument -w \
  -e class com.yuldash.app.TaxiProtectedOfferInstrumentedTest \
  com.yuldash.app.test/androidx.test.runner.AndroidJUnitRunner | tr -d '\r' | tee "$result"
if [[ $(grep -Ec '^OK \(9 tests\)[[:space:]]*$' "$result") != 1 ]] ||
   grep -Eq 'FAILURES|INSTRUMENTATION_FAILED|shortMsg=' "$result"; then
  echo "Taxi recovery and payment instrumentation did not pass all nine tests" >&2
  exit 1
fi
