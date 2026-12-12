# ops-sql-agent

Türkçe soruları SQL'e çeviren, yazma işlemlerinde insan onayı isteyen MCP + LangGraph tabanlı operasyon agent'ı.

> 🚧 Geliştirme aşamasında (Faz 3 — MCP server).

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

## Veritabanı güvenliği

| Rol | Yetki |
|---|---|
| `agent_reader` | `olist` ve `ops` şemalarında sadece `SELECT`; oturum varsayılanı read-only |
| `agent_writer` | Sadece `ops.escalations` üzerinde `INSERT` (+ sequence `USAGE`) |
| İkisi de | Superuser değil, `statement_timeout = 5s`, `public` şemasına ve temp tablolara erişim yok |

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

## Veri seti

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) — **CC BY-NC-SA 4.0**.
Ham CSV'ler repoya dahil değildir; `data/raw/` altına indirilmelidir.
