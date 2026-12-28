-- ============================================================================
-- Supabase RLS(Row Level Security) 적용 — Phase 6 보안 (2026-12-15, ADR 0003)
-- ============================================================================
-- 왜 필요한가:
--   Supabase는 모든 public 테이블을 REST API로 자동 공개한다. RLS가 꺼져 있으면
--   프로젝트 URL + anon(public) 키만 알아도 누구나 지갑·거래내역을 읽고 고칠 수 있다.
--   anon 키는 "공개돼도 되는 키"로 설계된 것이라, 보호는 RLS가 맡아야 한다.
--
-- 이 앱의 접근 방식:
--   브라우저가 DB에 직접 붙지 않고 서버(Streamlit 서버, GitHub Actions)만 접근한다.
--   → 서버는 service_role 키(RLS 우회)를 쓰고, anon/authenticated 역할에는
--     정책을 하나도 주지 않는다 = 기본 거부(deny-by-default).
--   다중 사용자 단계(Supabase Auth 도입)에서는 아래 "향후 정책 예시"처럼
--   auth.uid() 기반 정책을 추가하면 된다.
--
-- ⚠️ 실행 순서 (반드시 이 순서로):
--   1) Supabase → Project Settings → API Keys에서 service_role(secret) 키 복사
--   2) Streamlit Cloud Secrets와 GitHub 저장소 Secrets에 SUPABASE_SERVICE_ROLE_KEY로 등록
--   3) 대시보드 "🩺 모니터링" 탭에서 "DB 키: service_role ✅" 확인
--   4) 그 다음 Supabase SQL Editor에서 이 파일 전체 실행
--   (순서를 바꾸면 anon 키만 쓰는 앱이 빈 포트폴리오를 보게 된다.
--    그때는 2)를 마치면 바로 정상으로 돌아온다 — 데이터는 지워지지 않는다.)
--
-- 되돌리기: 맨 아래 "롤백" 블록 참고. 이 스크립트는 여러 번 실행해도 안전하다(idempotent).
-- ============================================================================

-- 1. 모니터링 하트비트 테이블 (init_db.sql에도 포함, 기존 DB용으로 여기서도 생성)
CREATE TABLE IF NOT EXISTS system_heartbeats (
    component VARCHAR(50) PRIMARY KEY,         -- 예: 'auto_trader'
    status VARCHAR(10) NOT NULL CHECK (status IN ('ok', 'degraded', 'failed')),
    details JSONB NOT NULL DEFAULT '{}'::jsonb, -- 분석 수·체결 수·첫 오류 등
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 1-2. 일별 자산 기록 테이블 (자산 곡선·일일 손실 한도용, init_db.sql에도 포함)
CREATE TABLE IF NOT EXISTS equity_snapshots (
    id BIGSERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    category VARCHAR(20) NOT NULL,
    snapshot_date DATE NOT NULL,
    cash DECIMAL(20, 2) NOT NULL,
    holdings_value DECIMAL(20, 2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(user_id, category, snapshot_date)
);

-- 1-3. 새 테이블은 Data API 권한이 자동으로 붙지 않으므로(2026-10-30부터 기존 프로젝트에도 적용)
--      서버 키(service_role)에만 직접 준다. 없으면 키가 맞아도 42501(permission denied)로 실패한다.
GRANT SELECT, INSERT, UPDATE, DELETE ON public.system_heartbeats, public.equity_snapshots TO service_role;
GRANT USAGE, SELECT ON SEQUENCE public.equity_snapshots_id_seq TO service_role;

-- 2. public 스키마의 모든 테이블에 RLS 켜기 (새로 추가된 테이블도 자동 포함)
DO $$
DECLARE
    t RECORD;
BEGIN
    FOR t IN
        SELECT tablename FROM pg_tables WHERE schemaname = 'public'
    LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
        RAISE NOTICE 'RLS enabled: %', t.tablename;
    END LOOP;
END $$;

-- 3. 뷰는 기본적으로 "뷰 소유자 권한"으로 실행돼 RLS를 우회한다 → 호출자 권한으로 바꾼다.
ALTER VIEW IF EXISTS public.latest_analysis SET (security_invoker = true);
ALTER VIEW IF EXISTS public.portfolio_details SET (security_invoker = true);

-- 4. 공개 역할이 함수를 직접 호출하지 못하게 한다.
REVOKE EXECUTE ON FUNCTION public.calculate_profit_loss(INTEGER, DECIMAL) FROM anon, authenticated;

-- 5. (명시) anon/authenticated용 정책은 만들지 않는다 → 모든 행 접근 거부.
--    service_role은 RLS를 우회하므로 서버 코드는 그대로 동작한다.

-- 6. 검증: 모든 테이블이 rowsecurity = true 여야 한다.
SELECT tablename, rowsecurity
FROM pg_tables
WHERE schemaname = 'public'
ORDER BY tablename;

-- ============================================================================
-- 향후 정책 예시 (다중 사용자 단계 — 지금은 실행하지 않음)
-- ============================================================================
-- wallets.user_id를 UUID(auth.users.id)로 바꾼 뒤:
-- CREATE POLICY "own wallets" ON public.wallets
--     FOR ALL TO authenticated
--     USING (user_id = auth.uid()) WITH CHECK (user_id = auth.uid());

-- ============================================================================
-- 롤백 (문제가 생겼을 때만, 주석을 풀고 실행)
-- ============================================================================
-- DO $$
-- DECLARE t RECORD;
-- BEGIN
--     FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
--         EXECUTE format('ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY', t.tablename);
--     END LOOP;
-- END $$;
