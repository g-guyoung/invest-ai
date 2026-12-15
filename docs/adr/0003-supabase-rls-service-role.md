# ADR 0003 — Supabase 보안: RLS 기본 거부 + 서버 전용 service_role 키

- 상태: 채택 (2026-12-15)

## 맥락
모든 테이블이 RLS 없이 열려 있었다. Supabase는 public 테이블을 REST API로 자동 공개하므로
프로젝트 URL과 anon 키만 있으면 누구나 지갑·거래내역을 읽고 고칠 수 있었다. anon 키는 원래
"공개돼도 되는 키"로 설계된 것이라 보호는 RLS가 맡아야 한다.

이 앱은 브라우저가 DB에 직접 붙지 않는다. Streamlit 서버와 GitHub Actions만 접근하는 단일 사용자 구조다.

## 결정
1. `scripts/enable_rls.sql`로 public 스키마의 **모든 테이블에 RLS를 켜고 anon/authenticated 정책은 만들지 않는다**(기본 거부).
2. 서버는 `SUPABASE_SERVICE_ROLE_KEY`(RLS 우회)를 쓴다. `resolve_supabase_key()`가 이 키를 우선하고, 없으면 기존 `SUPABASE_KEY`로 동작한다(하위 호환, 무중단 전환).
3. 뷰는 `security_invoker = true`로 바꿔 뷰 소유자 권한으로 RLS를 우회하지 못하게 하고, 함수 실행 권한은 공개 역할에서 회수한다.
4. 대시보드 모니터링 탭에 현재 키 역할(service_role / anon)을 표시해 전환 상태를 눈으로 확인한다. 키 값은 절대 출력하지 않는다.

## 대안
- **anon 키 + `user_id = 1` 정책**: anon 키를 아는 누구나 user 1로 접근 가능 → 보호 효과 없음. 기각.
- **Supabase Auth 도입 + `auth.uid()` 정책**: 다중 사용자 단계에서 필요. 지금은 로그인 화면·UUID 마이그레이션 비용이 커 보류(스크립트에 예시 정책 주석으로 남김).

## 결과
- 공개 키가 유출돼도 데이터 접근이 불가능하다.
- service_role 키는 RLS를 우회하므로 **서버 Secrets에만** 두고 절대 클라이언트·저장소에 넣지 않는다.
- 적용 순서(키 등록 → SQL 실행)를 지키지 않으면 anon 키만 가진 앱이 빈 포트폴리오를 본다. 데이터는 지워지지 않고 키 등록 즉시 복구된다.
