#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON="python3"
if [[ -x .venv/bin/python ]]; then
  PYTHON=".venv/bin/python"
fi

# Long local runs can corrupt work in progress when the disk fills (docs/development-workflow.md,
# "Local run hygiene"). Read-only; CARVIS_MIN_FREE_GIB changes the minimum.
echo "== Disk space =="
bash scripts/check-disk-space.sh

echo "== Backend tests =="
"$PYTHON" -m pytest backend/tests -q

echo "== Python compilation =="
"$PYTHON" -m compileall -q backend

echo "== Conversation state machine =="
swiftc -module-cache-path /tmp/carvis-conversation-swift-cache \
  ios/Carvis/Carvis/Assistant/ConversationMachine.swift \
  ios/Tests/ConversationMachineTests.swift \
  -o /tmp/carvis-conversation-tests
/tmp/carvis-conversation-tests

echo "== Voice session controller =="
swiftc -module-cache-path /tmp/carvis-voice-swift-cache \
  ios/Carvis/Carvis/Assistant/VoiceSessionController.swift \
  ios/Carvis/Carvis/Assistant/ConversationCall.swift \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Carvis/Carvis/Backend/V1/V1Calls.swift \
  ios/Tests/VoiceSessionControllerTests.swift \
  -o /tmp/carvis-voice-session-tests
/tmp/carvis-voice-session-tests

echo "== Phone audio route policy =="
swiftc -module-cache-path /tmp/carvis-phone-route-swift-cache \
  ios/Carvis/Carvis/Speech/PhoneAudioRoutePolicy.swift \
  ios/Tests/PhoneAudioRoutePolicyTests.swift \
  -o /tmp/carvis-phone-route-tests
/tmp/carvis-phone-route-tests

echo "== Wake phrase matcher =="
swiftc -module-cache-path /tmp/carvis-wake-swift-cache \
  ios/Carvis/Carvis/Glasses/WakePhraseMatcher.swift \
  ios/Tests/WakePhraseMatcherTests.swift \
  -o /tmp/carvis-wake-tests
/tmp/carvis-wake-tests

echo "== Dial, cues and shell tabs =="
swiftc -module-cache-path /tmp/carvis-dial-swift-cache \
  ios/Carvis/Carvis/Assistant/ConversationMachine.swift \
  ios/Carvis/Carvis/Design/DialState.swift \
  ios/Carvis/Carvis/Design/CarvisCue.swift \
  ios/Carvis/Carvis/Design/DialGeometry.swift \
  ios/Carvis/Carvis/Views/Shell/ShellTabs.swift \
  ios/Tests/DialStateTests.swift \
  -o /tmp/carvis-dial-tests
/tmp/carvis-dial-tests

echo "== Design system: sign-in code, resend clock, names, vocabulary, tab re-tap, icons =="
swiftc -module-cache-path /tmp/carvis-design-swift-cache \
  ios/Carvis/Carvis/Views/Access/SignInCode.swift \
  ios/Carvis/Carvis/Design/CarvisIcon.swift \
  ios/Carvis/Carvis/Views/Shell/ShellTabs.swift \
  ios/Tests/DesignSystemTests.swift \
  -o /tmp/carvis-design-tests
/tmp/carvis-design-tests

echo "== Design Lab: dial poses, choreography, cues and the scripted call =="
swiftc -D DEBUG -module-cache-path /tmp/carvis-lab-swift-cache \
  ios/Carvis/Carvis/Assistant/ConversationMachine.swift \
  ios/Carvis/Carvis/Design/DialState.swift \
  ios/Carvis/Carvis/Design/DialGeometry.swift \
  ios/Carvis/Carvis/Design/DialPose.swift \
  ios/Carvis/Carvis/Design/DialBars.swift \
  ios/Carvis/Carvis/Design/CallChoreography.swift \
  ios/Carvis/Carvis/Design/CarvisCue.swift \
  ios/Carvis/Carvis/Design/CueSynthesis.swift \
  ios/Carvis/Carvis/Views/Call/LiveCallModel.swift \
  ios/Carvis/Carvis/Lab/DesignLabScript.swift \
  ios/Tests/DesignLabTests.swift \
  -o /tmp/carvis-lab-tests
/tmp/carvis-lab-tests

echo "== Bay Mode and wake feasibility =="
swiftc -module-cache-path /tmp/carvis-bay-swift-cache \
  ios/Carvis/Carvis/Assistant/ConversationMachine.swift \
  ios/Carvis/Carvis/Design/DialState.swift \
  ios/Carvis/Carvis/Glasses/WakePhraseMatcher.swift \
  ios/Carvis/Carvis/BayMode/BayModeMachine.swift \
  ios/Carvis/Carvis/BayMode/WakeFeasibility.swift \
  ios/Tests/BayModeTests.swift \
  -o /tmp/carvis-bay-tests
/tmp/carvis-bay-tests
swiftc -module-cache-path /tmp/carvis-v1-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Auth/SupabaseAuth.swift \
  ios/Tests/V1ContractTests.swift \
  -o /tmp/carvis-v1-tests
/tmp/carvis-v1-tests
swiftc -module-cache-path /tmp/carvis-garage-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Tests/GarageTests.swift \
  -o /tmp/carvis-garage-tests
/tmp/carvis-garage-tests
swiftc -module-cache-path /tmp/carvis-answer-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Tests/AnswerTests.swift \
  -o /tmp/carvis-answer-tests
/tmp/carvis-answer-tests
swiftc -module-cache-path /tmp/carvis-call-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Carvis/Carvis/Backend/V1/V1Calls.swift \
  ios/Carvis/Carvis/Assistant/ConversationCall.swift \
  ios/Tests/V1CallTests.swift \
  -o /tmp/carvis-call-tests
/tmp/carvis-call-tests
swiftc -module-cache-path /tmp/carvis-job-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Jobs/JobJourney.swift \
  ios/Carvis/Carvis/Jobs/Dictation.swift \
  ios/Tests/JobTests.swift \
  -o /tmp/carvis-job-tests
/tmp/carvis-job-tests
swiftc -module-cache-path /tmp/carvis-dictation-swift-cache \
  ios/Carvis/Carvis/Speech/MicrophoneClaims.swift \
  ios/Carvis/Carvis/Jobs/Dictation.swift \
  ios/Tests/DictationTests.swift \
  -o /tmp/carvis-dictation-tests
/tmp/carvis-dictation-tests
swiftc -module-cache-path /tmp/carvis-manager-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Jobs/JobJourney.swift \
  ios/Carvis/Carvis/Jobs/Dictation.swift \
  ios/Carvis/Carvis/Backend/V1/V1Manager.swift \
  ios/Carvis/Carvis/Views/Shell/ShellTabs.swift \
  ios/Carvis/Carvis/Manager/ManagerJourney.swift \
  ios/Tests/ManagerTests.swift \
  -o /tmp/carvis-manager-tests
/tmp/carvis-manager-tests
swiftc -module-cache-path /tmp/carvis-history-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Backend/V1/V1Manager.swift \
  ios/Carvis/Carvis/Backend/V1/V1History.swift \
  ios/Carvis/Carvis/Backend/V1/V1Account.swift \
  ios/Carvis/Carvis/History/HistoryJourney.swift \
  ios/Carvis/Carvis/Account/AccountJourney.swift \
  ios/Tests/HistoryAccountTests.swift \
  -o /tmp/carvis-history-tests
/tmp/carvis-history-tests

echo "== Call stage feed, answer value, transcript revision and work context =="
swiftc -module-cache-path /tmp/carvis-callfeed-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Views/Call/CallFeed.swift \
  ios/Carvis/Carvis/Assistant/ConversationMachine.swift \
  ios/Carvis/Carvis/Design/DialState.swift \
  ios/Carvis/Carvis/Views/Home/WorkContext.swift \
  ios/Carvis/Carvis/Views/Shell/DialFlightMath.swift \
  ios/Tests/CallFeedTests.swift \
  -o /tmp/carvis-callfeed-tests
/tmp/carvis-callfeed-tests

echo "== Less manual: remembered workspace, VIN check digit and scan reader, dictation mic envelope =="
swiftc -module-cache-path /tmp/carvis-lessmanual-swift-cache \
  ios/Carvis/Carvis/Auth/WorkspaceMemory.swift \
  ios/Carvis/Carvis/Garage/VINCheck.swift \
  ios/Carvis/Carvis/Jobs/MicLevel.swift \
  ios/Carvis/Carvis/Views/Shell/DialFlightMath.swift \
  ios/Tests/LessManualTests.swift \
  -o /tmp/carvis-lessmanual-tests
/tmp/carvis-lessmanual-tests

echo "== Work screens: job track, dictation dial, next job, manager filters, team order, expiry, RO label =="
swiftc -module-cache-path /tmp/carvis-workflow-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Backend/V1/V1Manager.swift \
  ios/Carvis/Carvis/Speech/MicrophoneClaims.swift \
  ios/Carvis/Carvis/Jobs/Dictation.swift \
  ios/Carvis/Carvis/Design/CarvisIcon.swift \
  ios/Carvis/Carvis/Jobs/WorkFlow.swift \
  ios/Tests/WorkFlowTests.swift \
  -o /tmp/carvis-workflow-tests
/tmp/carvis-workflow-tests

echo "== Design Lab fixture backend: every fixture reply decodes with the app's decoders =="
swiftc -D DEBUG -module-cache-path /tmp/carvis-lab-fixture-swift-cache \
  ios/Carvis/Carvis/Backend/V1/V1Contract.swift \
  ios/Carvis/Carvis/Backend/V1/V1Client.swift \
  ios/Carvis/Carvis/Backend/V1/V1Answers.swift \
  ios/Carvis/Carvis/Backend/V1/V1Vehicles.swift \
  ios/Carvis/Carvis/Backend/V1/V1Jobs.swift \
  ios/Carvis/Carvis/Backend/V1/V1Manager.swift \
  ios/Carvis/Carvis/Backend/V1/V1History.swift \
  ios/Carvis/Carvis/Backend/V1/V1Account.swift \
  ios/Carvis/Carvis/Backend/V1/V1Calls.swift \
  ios/Carvis/Carvis/Auth/SupabaseAuth.swift \
  ios/Carvis/Carvis/History/HistoryJourney.swift \
  ios/Carvis/Carvis/Account/AccountJourney.swift \
  ios/Carvis/Carvis/Views/Shell/ShellTabs.swift \
  ios/Carvis/Carvis/Lab/Fixtures/LabFixtureData.swift \
  ios/Carvis/Carvis/Lab/Fixtures/LabFixtureServer.swift \
  ios/Tests/LabFixtureTests.swift \
  -o /tmp/carvis-lab-fixture-tests
/tmp/carvis-lab-fixture-tests

echo "== SpacetimeDB TypeScript =="
if [[ ! -x backend/spacetimedb/module/node_modules/.bin/tsc ]]; then
  echo "Missing module dependencies. Run: npm ci --prefix backend/spacetimedb/module" >&2
  exit 1
fi
backend/spacetimedb/module/node_modules/.bin/tsc \
  --project backend/spacetimedb/module/tsconfig.json --noEmit

echo "== Apple configuration =="
plutil -lint \
  ios/Carvis/Carvis-Info.plist \
  ios/Carvis/Carvis.entitlements \
  ios/Carvis/Carvis.xcodeproj/project.pbxproj

echo "== iOS simulator build =="
if xcodebuild -version >/dev/null 2>&1; then
  xcodebuild -project ios/Carvis/Carvis.xcodeproj -scheme Carvis \
    -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
else
  echo "SKIP: full Xcode is unavailable; Command Line Tools cannot build the iOS app."
fi

echo "== Repository structure =="
test ! -d frontend
test ! -d carvis-module
test -f backend/spacetimedb/module/src/index.ts
bash scripts/check-docs.sh

echo "== Manager web dashboard (node --test) =="
node --test web/tests/*.test.mjs

echo "== Review packet tests =="
bash scripts/tests/review-scope-test.sh

echo "== Workflow script tests =="
bash scripts/tests/check-disk-space-test.sh

echo "== CI plan and gate script tests =="
PYTHON="$PYTHON" bash scripts/tests/ci-scripts-test.sh
"$PYTHON" scripts/tests/ci-workflow-test.py

echo "All available repository checks passed."
