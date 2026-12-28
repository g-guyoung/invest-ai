# models/

매매 신호 분류 모델. 매주 `.github/workflows/train_model.yml`이 다시 학습해 이 폴더에 커밋한다.

- `signal_classifier.joblib` — 시장별 분류기. 이 저장소가 학습한 파일만 둔다 (joblib은 읽을 때 코드를 실행할 수 있음).
- `metrics.json` — 학습에 쓰지 않은 최근 20% 기간의 성적표.

직접 학습: `python scripts/train_model.py` (성적만 보려면 `--dry-run`). 설계는 `docs/adr/0005-ml-signal-classifier.md`.
