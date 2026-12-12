# ops-sql-agent

Türkçe soruları SQL'e çeviren, yazma işlemlerinde insan onayı isteyen MCP + LangGraph tabanlı operasyon agent'ı.

> 🚧 Geliştirme aşamasında (Faz 1 — veri ve DB güvenliği).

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

## Veri seti

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) — **CC BY-NC-SA 4.0**.
Ham CSV'ler repoya dahil değildir; `data/raw/` altına indirilmelidir.
