# Herdr Agent Browser

Herdr 데스크톱의 Spaces와 Agents를 한 사이드바로 묶습니다. 같은 프로젝트에서 여러 AI를 실행하면 각 Space 아래에 터미널이 나타나고, 각 터미널 아래에 그 세션의 서브에이전트가 나타납니다. 기본으로 등록된 AI는 Codex입니다.

## 설치

macOS 또는 Linux에서 Herdr 데스크톱과 `hc`, Python 3.9 이상이 필요합니다. Herdr 앱을 한 번 열어 레이아웃을 생성하세요. Codex 어댑터는 Codex CLI 0.174의 실험적 App Server 인터페이스를 사용합니다.

GitHub Releases의 `herdr-agent-browser.zip`을 풀거나 저장소를 체크아웃하세요. **Mac에서는 Finder에서 `Herdr에 적용.command`를 더블클릭**하면 설치, 모드 검사, 레이아웃 전환을 차례로 실행합니다. 터미널에서 직접 적용하려면 `install.py`가 있는 디렉터리에서 아래 명령을 실행하세요.

```sh
python3 install.py
herdr-app check "$HOME/.config/herdr-app/mods/agent-browser"
herdr-app do layout.switch --name agent-browser
```

설치기는 현재 레이아웃에서 두 목록을 합친 `agent-browser` 레이아웃을 별도로 만듭니다. 원래 레이아웃은 Herdr 레이아웃 선택기에서 다시 선택할 수 있습니다. 커스텀 레이아웃에서 Spaces/Agents 블록을 찾지 못하면 `python3 install.py --layout main`으로 기본 레이아웃을 바탕으로 설치하세요. 업데이트할 때도 같은 명령을 실행합니다.

기본 설치는 Codex의 `hooks.json`에 이 터미널과 세션 ID를 연결하는 `SessionStart` 훅을 추가합니다. **Codex에서 `/hooks`를 열어 해당 명령을 검토하고 신뢰한 뒤 새 세션을 시작하세요.** 이미 실행 중인 세션은 아래의 수동 연결을 사용할 수 있습니다. Codex를 사용하지 않거나 수동 연결만 원하면 `python3 install.py --no-codex-hook`으로 설치하세요. 별도 프로필 경로는 `--app-home`, `--codex-home`으로 지정합니다. 조회하는 Codex는 실행 중인 세션과 같은 `CODEX_HOME`과 CLI를 사용해야 합니다.

## 사용

![Herdr의 같은 Codex 세션 아래 activity_test와 activity_count가 동시에 작업 중인 화면](docs/images/herdr-concurrent-subagents.png)

위 화면은 두 서브에이전트가 각각 화면 테스트와 기능 구현을 맡았을 때 캡처했습니다.

Space 이름 옆의 **☆**를 누르면 에이전트 트리와 함께 사이드바 위 **즐겨찾기**에 고정됩니다. 다시 **★**를 누르면 원래 목록 순서로 돌아갑니다. 이름을 바꾸거나 앱을 재시작해도 고정 상태가 유지됩니다. 열린 Space만 표시되며, **나머지 Spaces**는 제목을 눌러 한꺼번에 접을 수 있습니다.

에이전트가 답변이나 승인을 기다리면 **요청중**, 작업이 끝나면 **완료**로 표시합니다. 연결된 세션에서는 어댑터가 확인한 입력 요청도 반영합니다. 마지막 공개 답변의 한국어·영어 질문은 문장 표현을 보고 판단하기 때문에 일부 표현은 감지되지 않을 수 있습니다.

1. **Space 행의 ＋**를 누르고 AI를 선택하면 그 Space의 새 탭에서 실행됩니다. 사이드바 상단의 **＋**는 새 Space를 만듭니다.
2. **AI 관리 → AI 추가**에서 표시 이름, 실행 명령, 서브에이전트 어댑터를 저장합니다. 실행 명령에는 따옴표로 묶은 인수 또는 JSON 문자열 배열을 쓸 수 있습니다. 예를 들어 `codex --model "모델명"`은 세 개의 인수로 전달됩니다. 쉘 확장이 필요한 명령은 실행 스크립트로 등록하세요.
3. **터미널 이름**을 누르면 해당 터미널로 이동합니다. 독립된 화면이 없는 Herdr 자식 터미널은 미리보기로 열립니다. **내부 서브에이전트**를 누르면 그 자식의 최근 공개 메시지와 도구 활동이 열립니다. 화살표로 Space와 터미널의 작업 목록을 접고 펼칠 수 있습니다.
4. 기존 터미널은 행 오른쪽의 **연결**에서 AI와 세션을 지정합니다. 이미 연결된 터미널은 **⋯**를 누르면 같은 창이 열립니다.

### 에이전트가 실행한 프로세스

로컬 에이전트 행의 **프로세스**를 누르면 해당 에이전트의 실행 중인 프로세스와 PID를 확인할 수 있습니다. 실행 머신은 목록 위에 표시합니다. **종료**는 `SIGTERM`, **강제 종료**는 `SIGKILL`을 선택한 PID에 보냅니다. 확인을 누르면 소유 관계와 프로세스가 같은지 다시 검사합니다.

목록은 창이 열려 있을 때 갱신하며, OS에서 해당 에이전트의 자식 관계를 확인할 수 있는 작업을 표시합니다. 부모와 분리된 뒤에도 사이드바에서 시작한 에이전트의 실행 식별자를 OS에서 읽을 수 있으면 표시합니다. 원격 에이전트나 별도 데몬에 맡긴 작업은 이 목록에서 조회할 수 없습니다.

### 기존 Codex 세션 연결

1. 연결할 부모 터미널의 **Codex 대화 입력창**에 `/status`를 입력합니다.
2. 상태 화면의 **Session** 항목에서 하이픈이 포함된 ID 전체를 복사합니다. 탭으로 표시되는 버전에서는 **Session** 탭을 여세요.
3. Herdr에서 같은 터미널의 **연결**을 누릅니다. **Codex**를 선택하고 **세션 ID**에 붙여 넣은 뒤 **연결**을 누릅니다.

![Herdr 세션 연결 창에서 Codex를 선택했을 때 보이는 세션 ID 입력란과 연결 버튼](docs/images/herdr-session-connect.png)

### 지원 어댑터

| 어댑터 | 동작 |
|---|---|
| Codex | 지정한 부모 스레드의 자손을 조회합니다. 공유 데몬에 접근할 수 있으면 라이브 상태를 읽고, 독립 서버로 조회할 때는 마지막에 기록된 턴 상태를 사용합니다. 비정상 종료 직후에는 기록이 늦을 수 있습니다. |
| Claude Code | `AI 관리`에서 이름 `Claude Code`, 명령 `claude`, 어댑터 `Claude Code`를 등록합니다. 사이드바에서 실행할 때만 세션 전용 플러그인(`--plugin-dir`)으로 추적 훅을 불러옵니다. 기존 Claude 설정 파일 경로와 인수는 그대로 전달됩니다. 자식의 시작·종료·작업 설명, 공개 메시지와 도구 이름을 표시합니다. 기존 로컬 세션은 남아 있는 기록으로 복원하며, 확인할 수 없는 상태는 ‘상태 미확인’으로 표시합니다. |
| 터미널만 | 등록한 CLI와 `hc run`으로 시작한 실제 자식 터미널을 보여줍니다. |
| 외부 어댑터 | 사용자가 지정한 로컬 실행 파일이 다른 AI의 자식 관계와 활동을 제공합니다. |

로컬 Space의 펼친 작업 트리와 열린 상세 화면은 약 4초마다 갱신합니다. 원격 Space에서는 Herdr의 터미널과 부모·자식 관계를 사용할 수 있습니다. 내부 스레드 조회와 훅은 로컬 머신용입니다.

## 다른 AI 연결

**외부 어댑터**를 선택한 뒤 실행 권한이 있는 파일의 절대 경로를 입력하세요. 어댑터는 호출마다 표준 입력에서 JSON 한 개를 받고 표준 출력으로 JSON 한 개를 반환합니다. 세션은 사이드바의 **연결**에서 지정합니다.

```json
{"version":1,"session":"root-session","detail":null}
```

```json
{
  "nodes": [
    {"id":"worker-1","parent":"root-session","title":"테스트 실패 원인 조사","status":"working"},
    {"id":"worker-2","parent":"worker-1","title":"회귀 테스트 확인","status":"done"}
  ],
  "detail":[]
}
```

자식 행을 클릭하면 `detail`에 그 자식 ID가 들어옵니다. 어댑터는 요청한 세션의 자손인지 확인한 후 `detail` 배열에 사람이 읽을 활동 기록을 문자열로 반환하세요. 각 노드에 선택적으로 `task` 문자열을 추가하면 사이드바의 두 번째 줄에 작업 설명이 나타납니다. 지원 상태는 `working`, `blocked`, `idle`, `done`, `error`, `unknown`입니다. 최상위 에이전트가 사용자 응답을 기다리는 동안에는 응답 객체에 `"rootStatus": "blocked"`를 포함하고, 요청이 해소되면 이 필드를 생략하세요. 조회에 실패하면 0이 아닌 종료 코드를 반환하세요.

Codex 어댑터는 로컬 App Server를 읽고, Claude 어댑터는 Herdr 앱 홈의 `data/agent-browser/claude/` 아래에 로컬 세션 이벤트를 저장하고 해당 세션의 기록을 읽습니다. 외부 어댑터는 로그인 사용자의 권한으로 실행됩니다.

## 개발과 배포

```sh
python3 -m unittest discover -s tests
node --test tests/*.test.mjs
python3 scripts/package.py
```

설치용 파일은 `dist/herdr-agent-browser.zip`입니다. 이 저장소를 GitHub에 연결하면 push와 pull request에서 테스트를 실행합니다. `v0.1.0` 같은 버전 태그를 올리면 GitHub Actions가 테스트를 거쳐 ZIP을 GitHub Release에 첨부합니다.
