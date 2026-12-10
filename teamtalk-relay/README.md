# TeamTalk AI 채팅 릴레이 큐

노래봇(TeamTalk)이 개인 메시지로 온 채팅을 척척이에게 보내고 답을 받는 우편함이다.

## 파일

- `inbox.json` — 봇이 채팅을 넣는 곳. 폴러(척척이 쪽)가 읽는다.
  `[{"id": "a1b2c3", "from": "호진", "user_id": 26, "text": "안녕", "ts": 1733832000, "status": "new"}]`
- `outbox.json` — 폴러가 답을 넣는 곳. 봇이 10초마다 확인해서 개인 메시지로 보낸다.
  `[{"id": "a1b2c3", "to_user_id": 26, "text": "안녕하세요!", "ts": 1733832010}]`

## 폴러가 할 일

1. `inbox.json`에서 `status`가 `"new"`인 메시지를 읽는다.
2. 답을 `outbox.json`에 같은 `id`로 추가한다. (기존 답은 지우지 않는다.)
3. (선택) `inbox.json`의 그 메시지 `status`를 `"answered"`로 바꾼다.

자세한 예시: 노래봇 코드 폴더의 `relay_poller.py`를 봐라.
