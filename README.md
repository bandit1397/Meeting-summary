# AI 회의록 (Meeting-summary)

휴대폰으로 녹음한 회의 파일을 올리면 **화자별 녹취록**, **간략 요약**, **PDF 회의록**을 만들어 주는 프로그램입니다.
유료 서비스 없이 **내 PC의 CPU로만** 처리하고, 녹음과 회의록은 외부로 나가지 않습니다.

```
휴대폰 녹음(M4A) → 업로드 → 음성→텍스트 → 화자 구분 → 간략 요약 → 화자 이름 수정 → PDF 저장
```

## 사용법

1. `run.bat`을 더블클릭하면 브라우저에서 http://localhost:8000 이 열립니다. 처음 실행할 때는 설치 때문에 몇 분 걸립니다.
2. **녹음 파일**을 고르고 회의 제목과 참석자 수를 정한 뒤 **회의록 만들기**를 누릅니다. 참석자 수는 알면 지정하는 편이 더 정확합니다.
3. 처리하는 동안 화면을 닫아도 됩니다. 끝나면 **최근 회의록**에서 열어 봅니다.
4. **전체 녹취록** 탭에서 `화자 A` → `김 팀장`처럼 이름을 바꾸면 녹취록·요약·PDF에 모두 반영됩니다.
5. **간략 요약** 탭에서 3줄 요약, 결정 사항, 할 일을 확인합니다.
6. **PDF로 저장**을 누르고 넣을 내용을 고른 뒤 다운로드합니다.

### 휴대폰에서 쓰기 (Tailscale)

PC에서 `run.bat --host 0.0.0.0`로 실행합니다. 휴대폰에서 Tailscale을 켜고 `http://<PC의 Tailscale 주소>:8000`에 접속합니다.
PC의 Tailscale 주소는 `tailscale ip -4` 명령으로 확인할 수 있습니다.

## 처리 시간 (이 PC: i5-7400 4코어 · RAM 8GB · GTX 1050 2GB)

음성 인식은 그래픽카드(GTX 1050)가 있으면 자동으로 쓰고, 없거나 문제가 생기면 CPU로 처리합니다.
CPU로 고정하려면 `MS_DEVICE=cpu`로 설정합니다. 어느 쪽이든 무료이고 외부로 보내는 것은 없습니다.

| 단계 | 사용 기술 | 1시간 녹음 기준 |
|---|---|---|
| 음성 → 텍스트 | faster-whisper **large-v3-turbo** (int8) | **그래픽카드 약 8분** (실측: 61초 녹음에 7.6초) / CPU 약 50분 (실측: 51초). 두 방식의 결과 텍스트는 같음 |
| 화자 구분 | sherpa-onnx (pyannote segmentation 3.0 + 화자 임베딩) | 약 15~30분 (실측: 61초 녹음에 27초) |
| 간략 요약 | Ollama + `qwen3:4b` | 약 10~20분 (추정) |

**1시간 녹음은 그래픽카드를 쓰면 대략 35~50분**, CPU만 쓰면 1시간 20분~1시간 40분 걸립니다 (추정).
작업마다 모델을 HDD에서 불러오고 준비하는 데 약 2~3분이 더 듭니다 (음성 인식 약 1분 30초, 요약 약 1분). 그래서 짧은 녹음도 최소 3~4분은 걸립니다.

단계마다 모델을 쓰고 바로 내려서 메모리 8GB 안에서 돌아가게 했습니다. 처리하는 동안 브라우저 탭을 많이 열어 두지 않는 것이 좋습니다.

## 처음 한 번 준비

| 항목 | 상태 / 방법 |
|---|---|
| Python 3.12 | 설치됨 (`py -3.12`) |
| 음성 인식 모델 | `D:\huggingface`에 이미 있음 (large-v3-turbo) |
| 화자 구분 모델 | `D:\models\diarization`에 이미 있음 |
| 요약 | Ollama가 `D:\Ollama`에, `qwen3:4b` 모델이 `D:\ollama\models`에 설치됨 |

Ollama를 설치하지 않아도 녹취록과 PDF는 만들어집니다. 요약만 빠집니다.
다른 PC에 설치할 때는 C: 공간이 부족할 수 있으니 D:로 설치합니다. 설치 파일이 약 2GB입니다.

```powershell
setx OLLAMA_MODELS D:\ollama\models
OllamaSetup.exe /DIR=D:\Ollama
D:\Ollama\ollama.exe pull qwen3:4b
```

Ollama는 PC를 켜면 자동으로 실행되고 작업 표시줄에 아이콘이 생깁니다. 요약할 때 GTX 1050을 자동으로 조금(약 0.8GB) 함께 씁니다.
그래서 녹취록을 읽는 단계가 CPU만 쓸 때보다 약 9배 빠릅니다. 음성 인식과 화자 구분은 CPU만 씁니다.
실측 결과, 1분짜리 대화 요약에 모델을 불러온 상태에서 약 50~75초 걸리고, 처음 불러올 때는 약 60초가 더 듭니다.

요약 모델 없이 만든 회의는 결과 화면의 **요약 만들기** 버튼으로 나중에 요약할 수 있습니다.

## 설정 (환경 변수)

| 변수 | 기본값 | 설명 |
|---|---|---|
| `MS_STT_MODEL` | `large-v3-turbo` | `large-v3`는 더 정확하지만 약 4배 느림 |
| `MS_LLM_MODEL` | `qwen3:4b` | 요약에 쓸 Ollama 모델 |
| `MS_DATA_DIR` | `data` | 녹음·회의록 저장 위치 |
| `MS_MODELS_DIR` | `D:\models` | 화자 구분 모델 위치 |
| `MS_CPU_THREADS` | CPU 코어 수 | 음성 인식 스레드 수 |

## 개발

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --prefer-binary -e ".[dev]"
.venv\Scripts\python -m pytest
```

구조: `src/meeting_summary/`
- `stt.py`: 음성 인식
- `diarize.py`: 화자 구분
- `align.py`: 발언과 화자 합치기
- `summarize.py`: 요약
- `pdf.py`: PDF 만들기
- `pipeline.py`: 처리 순서
- `server.py`: API
- `web/`: 화면

녹음 파일과 회의록(`data/`)은 `.gitignore`에 들어 있어 GitHub에 올라가지 않습니다.
