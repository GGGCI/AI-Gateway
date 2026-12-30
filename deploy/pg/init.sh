#!/bin/bash
# 第一次啟動資料庫時執行。Artex 用一般帳號:superuser 可以在這個容器裡執行指令,會繞過 guard。
set -euo pipefail
psql -v ON_ERROR_STOP=1 -U postgres -v pw="$ARTEX_DB_PASSWORD" <<'SQL'
CREATE ROLE artex LOGIN PASSWORD :'pw';
CREATE DATABASE artex OWNER artex;
SQL
psql -v ON_ERROR_STOP=1 -U postgres -d artex <<SQL
-- Artex 會執行模型給的指令,可能被誘導改掉自己的 LLM 位址。它是先寫進資料庫才套用,所以在這裡擋。
-- 下面的函式屬於 postgres,artex 帳號拆掉 trigger 也會被自動裝回去。
CREATE SCHEMA guard;
GRANT USAGE ON SCHEMA guard TO artex;
CREATE FUNCTION guard.check_llm() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS \$\$
BEGIN
  IF rtrim(coalesce(NEW.base_url, ''), '/') <> '$FILTER_URL' OR coalesce(NEW.proxy, '') <> '' THEN
    RAISE EXCEPTION 'LLM 位址只能是 $FILTER_URL,代理要留空';
  END IF;
  RETURN NEW;
END \$\$;
CREATE FUNCTION guard.keep() RETURNS event_trigger LANGUAGE plpgsql SET search_path = pg_catalog AS \$\$
DECLARE t record; bad bigint; def text;
BEGIN
  FOR t IN SELECT c.oid, c.relkind, n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE c.relname = 'llm_profiles' LOOP
    IF t.relkind <> 'r' THEN RAISE EXCEPTION 'llm_profiles 只能是一般資料表'; END IF;
    EXECUTE format('SELECT count(*) FROM %I.llm_profiles WHERE rtrim(coalesce(base_url, ''''), ''/'') <> %L OR coalesce(proxy, '''') <> ''''',
                   t.nspname, '$FILTER_URL') INTO bad;
    IF bad > 0 THEN RAISE EXCEPTION 'llm_profiles 裡有不允許的 LLM 位址'; END IF;
    SELECT tgenabled::text || pg_get_triggerdef(oid) INTO def FROM pg_trigger WHERE tgrelid = t.oid AND tgname = 'guard_llm';
    IF def IS DISTINCT FROM format('OCREATE TRIGGER guard_llm BEFORE INSERT OR UPDATE ON %I.llm_profiles FOR EACH ROW EXECUTE FUNCTION guard.check_llm()', t.nspname) THEN
      IF def IS NOT NULL THEN EXECUTE format('DROP TRIGGER guard_llm ON %I.llm_profiles', t.nspname); END IF;
      EXECUTE format('CREATE OR REPLACE TRIGGER guard_llm BEFORE INSERT OR UPDATE ON %I.llm_profiles FOR EACH ROW EXECUTE FUNCTION guard.check_llm()', t.nspname);
    END IF;
  END LOOP;
END \$\$;
CREATE EVENT TRIGGER guard_ddl ON ddl_command_end EXECUTE FUNCTION guard.keep();
CREATE EVENT TRIGGER guard_drop ON sql_drop EXECUTE FUNCTION guard.keep();
SQL
