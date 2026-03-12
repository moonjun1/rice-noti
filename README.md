# 🍱 Rice Noti

**@oakwood_cafeteria_seoul** 인스타그램을 자동 모니터링해서 매일 **12:20분**에 오늘의 메뉴를 슬랙으로 전송하는 알림 봇입니다.

---

## 어떻게 작동하나요?

```
📸 Instagram @oakwood_cafeteria_seoul
           ↓
   instaloader로 최신 게시물 스크래핑
           ↓
   평일(월~금) + 한국 공휴일 아닌지 확인
           ↓
   10:30 ~ 12:30 시간대인지 확인
           ↓
      Slack Webhook으로 전송
           ↓
        📱 Slack 알림!
```

### 두 가지 알림 모드

| 모드 | 설명 |
|------|------|
| **12:20 고정 알림** | 매일 12:20분에 오늘의 최신 메뉴를 슬랙으로 전송 |
| **새 게시물 감지** | 10:30~12:30 사이 15분마다 체크, 새 게시물 올라오면 즉시 전송 |

### 스킵 조건

- 토요일 / 일요일
- 한국 공휴일 (삼일절, 어린이날, 광복절 등 자동 인식)
- 이미 오늘 알림을 보낸 경우 (중복 방지)

---

## 인스타그램 & 슬랙 알림 미리보기

### 인스타그램 (@oakwood_cafeteria_seoul)
![Oakwood Cafeteria Instagram](docs/instagram_preview.png)

---

## 설치 방법

### 1. 저장소 클론

```bash
git clone https://github.com/moonjun1/rice-noti.git
cd rice-noti
```

### 2. 패키지 설치

```bash
pip3 install -r requirements.txt
```

### 3. 환경변수 설정

```bash
cp .env.example .env
```

`.env` 파일 열어서 슬랙 웹훅 URL 입력:

```env
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/YOUR/WEBHOOK/URL
INSTAGRAM_ACCOUNT=oakwood_cafeteria_seoul
CHECK_INTERVAL_MINUTES=15
NOON_HOUR=12
NOON_MINUTE=20
```

### 4. 슬랙 웹훅 URL 만들기

1. https://api.slack.com/apps 접속
2. **"Create New App"** → "From scratch"
3. 앱 이름 입력 + 워크스페이스 선택
4. 왼쪽 메뉴 **"Incoming Webhooks"** → "Activate" 켜기
5. **"Add New Webhook to Workspace"** → 채널 선택
6. 생성된 URL 복사 → `.env`에 붙여넣기

---

## 실행 방법

```bash
# 기본 실행 (12:20 알림 + 새 게시물 감지 동시)
python3 main.py

# 지금 바로 한 번 테스트
python3 main.py --once

# 새 게시물 감지만
python3 main.py --mode poll

# 12:20 알림만
python3 main.py --mode noon
```

---

## Mac 자동 시작 설정 (launchd)

맥 로그인 시 자동으로 백그라운드 실행:

```bash
# 등록 (최초 1회)
cp com.xl8.rice.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.xl8.rice.plist

# 중지
launchctl unload ~/Library/LaunchAgents/com.xl8.rice.plist

# 다시 시작
launchctl load ~/Library/LaunchAgents/com.xl8.rice.plist

# 로그 확인
tail -f logs/rice.log
```

---

## 오늘 알림만 끄기

```bash
# 오늘 날짜로 변경해서 실행
python3 -c "from state import set_last_noon_sent_date; set_last_noon_sent_date('2026-03-12')"
```

---

## 프로젝트 구조

```
rice-noti/
├── main.py               # 진입점 - 스케줄러 실행 및 평일/공휴일 체크
├── instagram.py          # instaloader로 인스타 최신 게시물 스크래핑
├── slack.py              # Slack Webhook 메시지 전송
├── scheduler.py          # 12:20 고정 알림 + 폴링 스케줄러
├── state.py              # 중복 방지용 상태 저장 (state.json)
├── com.xl8.rice.plist    # Mac launchd 자동시작 설정
├── .env.example          # 환경변수 템플릿
├── requirements.txt
└── docs/
    └── instagram_preview.png
```

---

## 기술 스택

| 라이브러리 | 용도 |
|-----------|------|
| **instaloader** | Instagram 공개 계정 스크래핑 (로그인 불필요) |
| **httpx** | Slack Webhook HTTP 요청 |
| **holidays** | 한국 공휴일 자동 감지 |
| **pytz** | 한국 시간대 (Asia/Seoul) 처리 |
| **python-dotenv** | 환경변수 관리 |
