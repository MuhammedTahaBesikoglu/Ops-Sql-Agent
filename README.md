# ops-sql-agent

Türkçe soruları SQL'e çeviren, yazma işlemlerinde insan onayı isteyen MCP + LangGraph tabanlı operasyon agent'ı.

> 🚧 Geliştirme aşamasında (Faz 6 — API + UI + Docker).

## Tek komutla çalıştırma (Docker)

Ön koşul: `data/raw/` altında Olist CSV'leri, `.env` (bkz. `.env.example`) ve bir LLM
(ör. host'ta çalışan Ollama + `LLM_MODEL=ollama:qwen2:latest`).

```bash
cp .env.example .env        # şifreleri ve LLM_MODEL'i doldur
docker compose up --build
```

| Servis | Adres | Görev |
|---|---|---|
| `ui` | http://localhost:8501 | Streamlit sohbet ekranı (sadece API ile konuşur, sır tutmaz) |
| `api` | http://localhost:8000/docs | FastAPI: `/chat`, `/chat/{thread_id}/decision`, `/threads/{thread_id}`, `/health` |
| `mcp` | http://localhost:8001/mcp | MCP server (streamable HTTP); Inspector/Claude Desktop ile de kullanılabilir |
| `loader` | – | İlk açılışta CSV'leri yükler, sonra "zaten yüklü" deyip çıkar |
| `db` | localhost:`POSTGRES_PORT` | PostgreSQL 16 |

- Bütün portlar sadece `127.0.0.1`'e açılır: API'de kimlik doğrulama yok, `reviewer` alanı beyana dayalı.
- Her servis sadece ihtiyaç duyduğu sırları alır: UI hiçbir şifre görmez, MCP admin şifresini görmez, API sadece checkpointer şifresini ve LLM anahtarını görür.
- Ollama host'ta çalışıyorsa container'lar ona `host.docker.internal` üzerinden erişir (`OLLAMA_BASE_URL_DOCKER`).

### API örnekleri

```bash
curl -s localhost:8000/chat -H 'content-type: application/json' \
  -d '{"message": "Toplam kaç sipariş var?"}'
# yazma isteği -> {"status": "pending_approval", "pending_approval": {...}, "thread_id": "..."}
curl -s localhost:8000/chat/<thread_id>/decision -H 'content-type: application/json' \
  -d '{"decision": "approve", "reviewer": "ayse"}'
curl -s localhost:8000/threads/<thread_id>
curl -s localhost:8000/health      # 200 ok / 503 degraded (mcp, db, checkpointer, llm)
```

## Hızlı başlangıç (geliştirme)

```bash
uv sync
cp .env.example .env                    # şifreleri değiştir
docker compose up -d db                 # şemalar + roller db/init/ ile ilk açılışta kurulur
uv run python scripts/load_olist.py     # data/raw/*.csv -> olist şeması
uv run pytest
```

> `db/init/` scriptleri sadece **boş** volume'da çalışır. Rolleri/şemaları değiştirdiysen:
> `docker compose down -v && docker compose up -d db`, ardından veriyi tekrar yükle.
> Var olan bir volume'a sadece yeni bir script eklemek için (ör. `04_agent_state.sql`):
> `docker compose exec -e AGENT_STATE_PASSWORD=... db psql -U postgres -d ops -f /docker-entrypoint-initdb.d/04_agent_state.sql`

## Veritabanı güvenliği

| Rol | Yetki |
|---|---|
| `agent_reader` | `olist` ve `ops` şemalarında sadece `SELECT`; oturum varsayılanı read-only |
| `agent_writer` | Sadece `ops.escalations` üzerinde `INSERT` (+ sequence `USAGE`) |
| `agent_state` | Sadece kendi `agent_state` şeması (LangGraph checkpoint tabloları); `olist`/`ops`'a hiç erişimi yok |
| Hepsi | Superuser değil, `statement_timeout = 5s`, `public` şemasına ve temp tablolara erişim yok |

Bu kurallar `tests/test_db_security.py` ile veritabanına karşı test edilir.
(`agent_writer` ayrıca sadece `ops.escalations.id` kolonunu okuyabilir; böylece
`INSERT ... RETURNING id` yeni kaydın id'sini döndürebilir.)

## MCP server

Veritabanına erişimin tamamı MCP server üzerinden geçer (resmi MCP Python SDK v2).

| Araç | Tür | Açıklama |
|---|---|---|
| `list_tables` | okuma | Erişilebilir tablolar, açıklamalar, tahmini satır sayıları |
| `describe_table` | okuma | Kolonlar, tipler, semantik açıklamalar, PK, notlar, 3 örnek satır |
| `get_business_definitions` | okuma | İş tanımları (SQL'leriyle), eş anlamlılar, ilişkiler |
| `run_select` | okuma | Doğrulanmış SELECT'i `agent_reader` ile çalıştırır |
| `create_escalation` | **yazma** | `ops.escalations`'a kayıt ekler, yeni `id`'yi döner (insan onayı gerekir) |

Resource: `semantic://schema` (`semantic/schema.yaml`).

```bash
# streamable HTTP (agent bu adrese bağlanır: MCP_SERVER_URL)
uv run python -m ops_sql_agent.mcp_server --transport streamable-http   # :8001/mcp
# stdio
uv run python -m ops_sql_agent.mcp_server --transport stdio
# tüm araçları gerçek transport üzerinden dene
uv run python scripts/mcp_smoke.py --stdio
uv run python scripts/mcp_smoke.py --url http://localhost:8001/mcp
# MCP Inspector ile (Node.js gerekir)
npx @modelcontextprotocol/inspector uv --directory . run python -m ops_sql_agent.mcp_server
```

### Claude Desktop (stdio)

`claude_desktop_config.json` içine (yolu kendi klasörünle değiştir):

```json
{
  "mcpServers": {
    "ops-sql-agent-db": {
      "command": "uv",
      "args": ["--directory", "C:/path/to/ops-sql-agent", "run", "python", "-m",
               "ops_sql_agent.mcp_server", "--transport", "stdio"]
    }
  }
}
```

Sunucu `.env` ve `semantic/schema.yaml` dosyalarını proje kökünden okur; Docker DB'nin çalışıyor olması yeterlidir.

## Agent (LangGraph)

Açık bir `StateGraph` (hazır ReAct agent değil):

```mermaid
flowchart LR
    S((START)) --> R[route]
    R -->|read / write| E[explore_schema]
    R -->|out_of_scope / clarify / desteklenmeyen yazma| X((END))
    E --> G[generate_sql] --> EX[execute_sql]
    EX -->|hata, deneme < 3| F[fix_sql] --> EX
    EX -->|read: sonuç / 3 deneme doldu| A[answer] --> X
    EX -->|write: etkilenecek siparişler| P[propose_action]
    P --> H{{human_approval<br/>interrupt}}
    H -->|onay| C[create_escalations] --> X
    H -->|red| RJ[reject_action] --> X
```

- **route**: soru okuma mı, yazma mı, kapsam dışı mı, belirsiz mi? (yapılandırılmış çıktı)
- **explore_schema**: LLM ilgili tabloları seçer; seçim semantik katmandaki ilişkilerle deterministik olarak tamamlanır (köprü tablolar eklenir, gereksiz `geolocation` çıkarılır, `agent/schema_selection.py`). `describe_table` + `get_business_definitions` (MCP) ile şema bağlamı kurulur; JOIN anahtarları ve referans tarihinden hesaplanmış tarih aralıkları ("geçen ay" vb.) prompt'a hazır yazılır
- **generate_sql / fix_sql**: `{reasoning, sql}`; hata mesajı (gerçek kolon listesiyle) düzeltmeye girdi olur, en fazla `MAX_SQL_ATTEMPTS` deneme
- **answer**: Türkçe cevap *sadece* sonuçtan. Cevaptaki her sayı sonuçla karşılaştırılır (`agent/grounding.py`); kaynağı olmayan sayı varsa LLM metni atılır, şablon cevap kullanılır

### İnsan onaylı yazma (human-in-the-loop)

"Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç." gibi bir istek:

1. **Okuma**: aynı SQL döngüsü, etkilenecek siparişleri bulan bir `SELECT` yazar (hiçbir şey yazmadan).
2. **propose_action**: plan hazırlanır: kaç sipariş, hangi `order_id`'ler, kullanılan SQL. Kayda yazılacak sebep talebin kendisidir (`Talep: ...`, LLM uydurmaz); öncelik talepteki ifadelerden çıkarılır ("acil", "kritik", "yüksek öncelik" → high; "düşük öncelik" → low; yoksa medium). Zaten eskalasyonu olan siparişler plandan çıkarılır; plan `MAX_ESCALATIONS`'ı aşarsa istek reddedilir.
3. **human_approval**: `interrupt()` ile durur. Onay `{"approved": true, "approved_by": "..."}` olmalı (pydantic, strict: `"yes"`, `1` gibi değerler geçersiz, istek beklemede kalır).
4. **create_escalations**: sadece onaydan sonra, MCP `create_escalation` (`agent_writer` rolü) ile. Red edilirse hiçbir şey yazılmaz; karar checkpoint'te kayıtlı kalır.

Bekleyen onaylar **Postgres checkpointer**'da (`agent_state` rolü/şeması) durur; süreç kapanıp açılsa da kaybolmaz.
Silme/güncelleme istekleri baştan reddedilir; MCP'de böyle bir araç yok, DB rolü de izin vermez.

```bash
uv run python -m ops_sql_agent.cli "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."
#  -> plan + "Onaylıyor musun? [e/h/Enter = sonra]"
uv run python -m ops_sql_agent.cli --pending <thread_id>                  # başka bir süreçten
uv run python -m ops_sql_agent.cli --resume <thread_id> --approve --approver ayse
uv run python -m ops_sql_agent.cli --resume <thread_id> --reject --note "yanlış dönem"
```

> Windows notu: psycopg'nin async modu Windows'un varsayılan event loop'unda çalışmadığı için checkpointer, senkron `PostgresSaver`'ı bir worker thread'de çalıştıran küçük bir adaptördür (`agent/checkpoint.py`).

Agent iş verisine yalnızca MCP üzerinden erişir (resmi SDK `mcp.Client`). LLM `LLM_MODEL` ile seçilir (`init_chat_model`), ör. `ollama:qwen2:latest`.

```bash
uv run python -m ops_sql_agent.cli "2018'de en çok sipariş alan 5 eyalet hangileri?"
uv run python -m ops_sql_agent.cli --url http://localhost:8001/mcp "..."   # çalışan MCP server'a bağlan
```

## Gözlemlenebilirlik (Langfuse)

`.env`'e `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` ve `LANGFUSE_HOST` (ör. `https://cloud.langfuse.com`) girilirse her agent çalıştırması bir trace olur (Langfuse Python SDK v5, `langfuse.langchain.CallbackHandler`):

- **trace** `ops-sql-agent.ask` (soru) veya `ops-sql-agent.resume` (onay/red). **Session = `thread_id`**: bir konuşmanın soruları ve onay kararı aynı session'da görünür.
- LangGraph **düğümleri**, her **LLM çağrısı** (model adı, token sayıları, maliyet) ve her **MCP tool çağrısı** (`mcp.run_select` vb.: argümanlar, sonuç, hata). Tool span'inin `langgraph_node` metadata'sı onu çağıran düğümü gösterir.
- Etiketler: `api`, `cli`; eval çalıştırmaları `eval-run-<tarih>` (Faz 8).
- Health check ve başlangıç sorguları trace'lenmez (Langfuse'u doldurmasın diye).

Anahtarlar yoksa uygulama aynen çalışır; tracing kapalıdır ve bir uyarı loglanır. Maliyeti Langfuse, modelin fiyat tablosundan hesaplar: yerel Ollama modellerinin fiyatı yoktur (maliyet 0 görünür); istenirse Langfuse'ta *Settings → Models* altından özel fiyat tanımlanabilir.

## Veri seti

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) — **CC BY-NC-SA 4.0**.
Ham CSV'ler repoya dahil değildir; `data/raw/` altına indirilmelidir.
