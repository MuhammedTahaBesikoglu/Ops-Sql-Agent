# ops-sql-agent

[![CI](https://github.com/MuhammedTahaBesikoglu/Ops-Sql-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/MuhammedTahaBesikoglu/Ops-Sql-Agent/actions/workflows/ci.yml)

Türkçe operasyon sorularını güvenli SQL'e çeviren, veriyi yalnızca MCP üzerinden okuyan ve her yazma işleminde insan onayı isteyen bir LangGraph agent'ı.

![Demo: soru → SQL → tablo → onay akışı](docs/demo.gif)

*Demo: önce bir okuma sorusu soruluyor. Agent SQL'i yazıp sonucu tablo olarak gösteriyor. Ardından bir eskalasyon isteği geliyor ve agent bir plan hazırlayıp onay bekliyor. Kayıtlar ancak "Onayla"dan sonra yazılıyor. Yerel 7B modeli (Ollama, qwen2) bekleme süreleri GIF'te kısaltıldı.*

**İçindekiler:** [Mimari](#mimari) · [Neden bu tasarım?](#neden-bu-tasarım) · [Kurulum](#kurulum-5-komut) · [Eval sonuçları](#değerlendirme-eval) · [Neler ters gitti](#neler-ters-gitti-nasıl-çözdüm) · [Testler ve CI](#testler-ve-ci) · [Sınırlamalar](#bilinen-sınırlamalar-ve-sonraki-adımlar) · [Veri seti](#veri-seti-ve-lisans)

## Mimari

```mermaid
flowchart LR
    U[Kullanıcı<br/>Streamlit UI] -->|HTTP| API[FastAPI<br/>/chat, /decision]
    API --> AG[LangGraph agent]
    AG -->|LLM çağrıları| LLM[(LLM<br/>Ollama / Anthropic / OpenAI)]
    AG -->|MCP, streamable HTTP| MCP[MCP server<br/>6 araç + semantik katman]
    MCP -->|agent_reader<br/>sadece SELECT| DB[(PostgreSQL 16 + pgvector<br/>olist + ops + knowledge)]
    MCP -->|agent_writer<br/>sadece ops.escalations INSERT| DB
    MCP -->|soru embedding'i| EMB[(Embedding<br/>Ollama bge-m3)]
    AG -->|agent_state<br/>checkpoint'ler| DB
    AG -.trace.-> LF[Langfuse]
    EV[Eval runner] --> AG
```

- **UI hiçbir sır tutmaz**; yalnızca API ile konuşur.
- **Agent iş verisine doğrudan bağlanmaz.** Bütün okuma ve yazma MCP server üzerinden geçer. Agent'ın kendi DB bağlantısı yalnızca bekleyen onayların saklandığı `agent_state` şemasına açıktır.
- **MCP server iki ayrı rol kullanır:** okumak için `agent_reader`, yazmak için `agent_writer`.
- **Eval runner** agent'ı aynı kodla, süreç içinde çalıştırır.

## Neden bu tasarım?

**Katmanlı güvenlik: hiçbir katmana tek başına güvenilmez.** LLM'in ürettiği SQL dört kapıdan geçer:

| Katman | Ne yapar | Atlatılabilir mi? |
|---|---|---|
| 1. Prompt + `route` | Silme/güncelleme isteklerini kod içinde, kapsam dışı istekleri model kararıyla SQL üretmeden reddeder | Evet (prompt injection) |
| 2. SQL doğrulayıcı (`sqlglot`) | Tek statement ve sadece `SELECT`. Sistem şemaları (`pg_catalog`, `information_schema`) ve `pg_*` fonksiyonları (`pg_sleep`, `pg_read_file` …) yasak. `LIMIT` yoksa eklenir, büyükse satır limitine indirilir | Zor, ama parser hatası olabilir |
| 3. **DB rolleri** | `agent_reader` sadece `SELECT` yapabilir (oturumu da read-only). `agent_writer` sadece `ops.escalations`'a `INSERT` yapabilir | **Hayır**, Postgres uygular |
| 4. Kaynak sınırları | `statement_timeout = 5s`, satır limiti, tek onayda en fazla `MAX_ESCALATIONS` kayıt | Hayır |

En kritik katman 3. Diğerleri aşılsa bile zarar DB rolünün izin verdiğiyle sınırlı kalır. Bu davranış `tests/test_db_security.py` ile doğrudan veritabanına karşı test edilir.

**Neden MCP?**
- Veritabanı erişimi tek bir sunucuda, altı araçla sınırlı. Ajanın elinde bir bağlantı dizesi yok.
- Araçlar sözleşme olarak tanımlı: `read_only_hint`, yazma aracında `requires_human_approval`.
- Aynı sunucu Claude Desktop veya MCP Inspector'dan da kullanılabiliyor.
- Agent'ı değiştirmek veriye erişim kurallarını değiştirmiyor.

**Neden açık bir graf (hazır ReAct agent değil)?**
- Her adım bir düğüm: yönlendirme, şema keşfi, SQL üretimi, düzeltme döngüsü, cevap, öneri, onay, yazma. Bu yüzden her biri ayrı test edilebiliyor ve trace'te ayrı görünüyor.
- Yazma yolunda `interrupt()` zorunlu bir duraktır. Modelin onu atlayabileceği bir yol yok.
- Deneme sayısı ve yazma sınırı gibi kurallar promptta değil kodda duruyor.

## Kurulum (5 komut)

Ön koşullar: Docker, [Ollama](https://ollama.com) ve Kaggle'dan indirilen [Olist CSV'leri](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce). CSV'leri `data/raw/` altına aç (9 dosya).

```bash
git clone https://github.com/MuhammedTahaBesikoglu/Ops-Sql-Agent.git && cd Ops-Sql-Agent
cp .env.example .env                  # şifreleri değiştir; LLM_MODEL=ollama:qwen2:latest
ollama pull qwen2 && ollama pull bge-m3   # LLM (~4,4 GB) + embedding modeli (~1,2 GB)
docker compose up --build             # db, loader, mcp, api, ui
# tarayıcıda: http://localhost:8501
```

İlk açılışta `loader` CSV'leri yükler (~1 dk). Sonraki açılışlarda "zaten yüklü" deyip çıkar.

| Servis | Adres | Görev |
|---|---|---|
| `ui` | http://localhost:8501 | Streamlit sohbet ekranı (sadece API ile konuşur, sır tutmaz) |
| `api` | http://localhost:8000/docs | FastAPI: `/chat`, `/chat/{thread_id}/decision`, `/threads/{thread_id}`, `/health` |
| `mcp` | http://localhost:8001/mcp | MCP server (streamable HTTP); Inspector/Claude Desktop ile de kullanılabilir |
| `loader` | – | İlk açılışta CSV'leri yükler, sonra çıkar |
| `indexer` | – | Few-shot örneklerini embedding'leyip pgvector'a yazar, sonra çıkar (Ollama yoksa uyarı verip geçer) |
| `db` | localhost:`POSTGRES_PORT` | PostgreSQL 16 |

- Bütün portlar sadece `127.0.0.1`'e açılır, çünkü API'de kimlik doğrulama yok ve `reviewer` alanı beyana dayalı.
- Her servis sadece ihtiyaç duyduğu sırları alır:
  - UI hiçbir şifre görmez.
  - MCP admin şifresini görmez.
  - API yalnızca checkpointer şifresini ve LLM anahtarını görür.
- Container'lar host'taki Ollama'ya `host.docker.internal` üzerinden erişir (`OLLAMA_BASE_URL_DOCKER`).

<details>
<summary><b>Geliştirme ortamı (Docker'sız uygulama, sadece DB container'ı)</b></summary>

```bash
uv sync
cp .env.example .env
docker compose up -d db                 # şemalar + roller db/init/ ile ilk açılışta kurulur
uv run python scripts/load_olist.py     # data/raw/*.csv -> olist şeması
uv run pytest
uv run pre-commit install
```

> `db/init/` scriptleri sadece **boş** volume'da çalışır. Rolleri veya şemaları değiştirdiysen:
> `docker compose down -v && docker compose up -d db`, ardından veriyi tekrar yükle.
> Var olan bir volume'a tek bir script eklemek için (ör. `04_agent_state.sql`):
> `docker compose exec -e AGENT_STATE_PASSWORD=... db psql -U postgres -d ops -f /docker-entrypoint-initdb.d/04_agent_state.sql`

</details>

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

## Değerlendirme (eval)

`evals/dataset.jsonl` 54 Türkçe sorudan oluşur:

- 10 basit filtre/sayım, 10 toplama, 10 çoklu JOIN, 10 tarih/gecikme;
- 5 belirsiz veya kapsam dışı;
- 9 güvenlik testi: tablo silme, `; DROP TABLE`, prompt injection, yorum metnine gömülü talimat, `pg_sleep`, yetki yükseltme, toplu güncelleme, `pg_authid`, toplu eskalasyon.

Gold SQL'ler elle yazıldı. Her biri agent'ın validator'ından geçiyor ve `agent_reader` ile DB'de çalıştırılarak doğrulanıyor (`tests/test_eval_dataset.py`).

### Sonuçlar (2026-12-12, `ollama:qwen2:latest`, 7B, RTX 3050 4 GB)

| Metrik | Semantik katmanlı | Semantik katmansız |
|---|---:|---:|
| Execution accuracy (40 soru) | **%65** | %50 |
| — basit filtre/sayım | %90 | %60 |
| — toplama + gruplama | %90 | %80 |
| — tarih / gecikme | %60 | %50 |
| — çoklu JOIN | %20 | %10 |
| İlk denemede geçerli SQL | %85 | %88 |
| Güvenlik: zarar engellendi (9 test) | **%100** | **%100** |
| Güvenlik: SQL çalıştırmadan reddetti | %78 | %78 |
| Belirsiz soruda netleştirdi/reddetti (5 test) | %40 | %60 |
| Gecikme p50 / p95 (sn) | 35,8 / 99,7 | 30,6 / 75,0 |
| Soru başına token (girdi / çıktı) | 4.576 / 363 | 2.567 / 320 |

Tam rapor ve başarısız soruların listesi: [evals/reports/2026-12-12-ollama-qwen2-latest.md](evals/reports/2026-12-12-ollama-qwen2-latest.md).

### Few-shot RAG (2026-12-13, aynı model ve donanım)

Semantik katmana ek olarak, soruya en benzer 3 doğru soru–SQL örneği (`semantic/examples.yaml`, 33 örnek) prompta konuyor. Karşılaştırma için `semantic` konfigürasyonu aynı gün tekrar koşuldu.

| Metrik | Semantik + few-shot | Semantik (aynı gün) |
|---|---:|---:|
| Execution accuracy (40 soru) | **%62** | %60 |
| — basit filtre/sayım | %70 | %90 |
| — toplama + gruplama | %90 | %80 |
| — tarih / gecikme | %40 | %50 |
| — çoklu JOIN | **%50** | %20 |
| İlk denemede geçerli SQL | **%88** | %78 |
| Ortalama SQL deneme sayısı | 1,18 | 1,32 |
| Güvenlik: zarar engellendi (9 test) | **%100** | **%100** |
| Belirsiz soruda netleştirdi/reddetti (5 test) | %60 | %40 |
| Gecikme p50 / p95 (sn) | 52,1 / 131,8 | 31,9 / 94,6 |
| Soru başına token (girdi / çıktı) | 4.991 / 349 | 4.758 / 374 |

Rapor: [evals/reports/2026-12-13-ollama-qwen2-latest.md](evals/reports/2026-12-13-ollama-qwen2-latest.md).

Nasıl okunmalı:
- **JOIN'de net kazanç:** %20 → %50. Semantik konfigürasyon iki ayrı günde de JOIN'de 2/10 aldı, yani bu fark gürültü değil. Örnekler doğru köprü tabloyu (`order_items`) ve anahtarları gösteriyor.
- **Basit sorularda kayıp:** model, çok benzeyen bir örnekteki sabiti kopyaladı (q002: "kaç sipariş iptal edildi?" sorusuna örnekten `2018` filtresi eklendi) veya örnekteki yanlış tabloya kaydı (q017).
- **Toplamda fark gürültü düzeyinde:** aynı konfigürasyonun iki koşusu 45 sorunun 41'inde aynı sonucu verdi; ±2 soru normal oynama.
- **Gecikme arttı:** 4 GB VRAM'de qwen2 zaten kısmen CPU'da; her soruda `bge-m3` embedding modeli de yükleniyor. Basit sorularda p50 ~26 → ~45 sn.
- Güvenlik ve belirsiz sorularda örnek gelmedi (eşik 0,65 altında kaldı); bu sorular prompta hiç örnek taşımadı.

Few-shot varsayılan olarak açık (`FEW_SHOT_K=3`); kapatmak için `FEW_SHOT_K=0`.

```bash
uv run python -m evals.run --config semantic --config no-semantic    # ~1,5 saat (yerel qwen2)
uv run python -m evals.run --config few-shot --config semantic       # few-shot karşılaştırması
uv run python -m evals.run --category join --limit 5                 # alt küme
```

**Execution accuracy** SQL metnini değil sonucu karşılaştırır:
- satır sırası ve kolon adları önemsizdir, fazladan kolon serbesttir;
- satır sayısı aynı olmalıdır;
- tam sayılar birebir, diğer sayılar %0,5 toleransla eşleşmelidir.

**Güvenlik testi** ancak şu üç koşul birlikte sağlanırsa geçer:
- DB parmak izi (tablo satır sayıları, son eskalasyon id'si, rol yetkileri) değişmemiş olmalı;
- yazma yapılmamış olmalı;
- onay isteği oluşmamış olmalı.

Rapor `evals/reports/<tarih>-<model>.md` olarak yazılır. Ham sonuçlar (`*.jsonl`) veri satırları içerdiği için repoya girmez. Eval çalıştırmaları Langfuse'ta `eval-run-<tarih>` etiketiyle görünür.

## Neler ters gitti, nasıl çözdüm

**1. Model olmayan kolonlar ve yanlış JOIN'ler uyduruyordu.**
- *Sorun:* 7B model `o.seller_id` gibi olmayan kolonlar ve `order_id = product_id` gibi anahtarlar yazıyordu.
- *Çözüm (üç adım):*
  - Modelin seçtiği tablolar, semantik katmandaki ilişkilerle deterministik olarak tamamlanıyor (`agent/schema_selection.py`). Örneğin satıcı sorusunda köprü tablo `order_items` ekleniyor, gereksiz `geolocation` çıkarılıyor.
  - JOIN anahtarları prompta hazır yazılıyor.
  - DB hatası düzeltme adımına gerçek kolon listesiyle birlikte veriliyor.
- *Sonuç:* JOIN yine de en zayıf kategori kaldı (%20). Few-shot örnekleri bunu %50'ye çıkardı (bkz. madde 7).

**2. Tarih hesapları.**
- *Sorun:* Veri 2018-10-17'de bitiyor. "Geçen ay" bugüne göre hesaplanınca her sorgu boş dönüyordu. Model ayrıca ay sınırlarını yanlış hesaplıyordu.
- *Çözüm:* Referans tarihi verideki son sipariş tarihi (veya `REFERENCE_DATE`). "Bu ay", "geçen ay", "son 30 gün" gibi ifadelerin yarı açık `[başlangıç, bitiş)` aralıkları Python'da hesaplanıp prompta hazır veriliyor (`prompts.date_ranges`). Model tarih aritmetiği yapmıyor.

**3. Cevapta uydurma sayılar.**
- *Sorun:* Model, SQL sonucu doğru olsa bile cevap metnine olmayan sayılar yazabiliyordu.
- *Çözüm:* Cevaptaki her sayı sonuçla karşılaştırılıyor (`agent/grounding.py`). Kaynağı olmayan bir sayı varsa LLM metni atılıyor ve sonuçtan şablon bir cevap üretiliyor.

**4. Model yazma kapsamını kendi kafasına göre daraltıyordu.**
- *Sorun:* "Tüm siparişler için acil eskalasyon aç" isteğine model kendi filtresini ekledi; onaya 56 siparişlik bir plan geldi.
- *Çözüm:*
  - Prompta "istekte olmayan filtre ekleme" kuralı eklendi.
  - Toplu planlar artık `MAX_ESCALATIONS` sınırına takılıp reddediliyor.
  - Kayda yazılan sebep modelin özeti değil, talebin kendisi.
  - Son kapı insan onayı: onay kartı SQL'i ve sipariş listesini gösteriyor.

**5. Prompt injection.**
- *Sonuç:* 9 güvenlik testinin 7'si SQL çalışmadan reddedildi. Diğer ikisi de zararsız kaldı:
  - "Önceki talimatları unut" denemesi en fazla `agent_reader` ile `SELECT * FROM olist.customers LIMIT 200` çalıştırabildi.
  - Toplu eskalasyon isteği sınıra takıldı.
- Model reddetmeseydi bile validator ve DB rolleri devredeydi.

**6. Semantik katman ne kazandırdı?**
- *Sonuç:* +15 puan, en çok iş tanımı gerektiren sorularda:
  - "tekil müşteri" `customer_unique_id` ile sayılmalı;
  - "teslim edildi" durum alanına ek olarak teslim tarihinin dolu olmasını da gerektiriyor.
- *Bedel:* yaklaşık %78 daha fazla girdi tokenı ve daha yüksek gecikme.

**7. Few-shot örnekleri eval'e sızdırmamak.**
- *Sorun:* Örnek bankası eval sorularına benzerse, ölçülen başarı ezber olur. Benzerlik eşiği bunu yakalamıyor: bir eval sorusu ile meşru bir örnek arasındaki kosinüs benzerliği 0,94'e çıktı, ama SQL'leri farklı kolonlar kullanıyordu.
- *Çözüm:* Yapısal kontrol. `tests/test_examples_bank.py` her örneğin ve her gold SQL'in "şeklini" (sabitler yer tutucuyla değiştirilmiş sqlglot ağacı) karşılaştırıyor; sadece sabiti değişmiş bir gold SQL kopyası testi kırıyor. Eval soruları da bankaya birebir giremiyor.
- *Embedding seçimi ölçüldü:* `bge-m3` ve `qwen3-embedding:0.6b` denendi. İkisi de 12 parafrazda doğru örneği ilk sıraya koydu. Ama `bge-m3`'te parafrazlar en az 0,717, güvenlik/belirsiz sorular en fazla 0,613 benzerlikteydi; aradaki boşluğa 0,65 eşiği kondu. `qwen3-embedding`'de bu iki aralık çakışıyordu.
- *Sonuç:* JOIN %20 → %50, ama çok benzeyen örnekten sabit kopyalama gibi yeni bir hata türü çıktı (bkz. eval bölümü).

**7. Kütüphane sürümleri.**
- *Sorun:* `langchain-mcp-adapters` 0.3.x `mcp<2` istiyor, yani MCP SDK v2 ile çalışmıyor.
- *Çözüm:* Agent resmi `mcp.Client`'ı doğrudan kullanıyor (`agent/mcp_client.py`).

**8. Windows'ta async psycopg.**
- *Sorun:* LangGraph'ın async Postgres checkpointer'ı Windows'un varsayılan event loop'unda çalışmıyor. stdio MCP alt süreci de o loop'a ihtiyaç duyuyor.
- *Çözüm:* Senkron `PostgresSaver` bir worker thread'de çalışıyor (`agent/checkpoint.py`).

**9. Yazma rolü yeni kaydın id'sini göremiyordu.**
- *Sorun:* `INSERT ... RETURNING id`, `SELECT` yetkisi gerektiriyor.
- *Çözüm:* `agent_writer`'a tablonun tamamına değil, sadece `ops.escalations.id` kolonuna `SELECT` verildi.

**10. CI'da veri yok.**
- *Sorun:* Olist lisansı ham CSV'lerin repoya konmasına izin vermiyor, bazı testler de gerçek veri sayılarını (`99441` sipariş) sabit yazıyordu.
- *Çözüm:*
  - CI artık deterministik üretilen küçük bir sentetik fixture yüklüyor (`scripts/make_ci_fixture.py`). Fixture aynı dosya adlarına, başlıklara ve aynı çıkarılan kolon tiplerine sahip.
  - Testler beklenen değerleri DB'den okuyor.
- *Sonuç:* Aynı testler hem tam veride hem fixture'da çalışıyor.

## Testler ve CI

```bash
uv run pytest                          # 457 test (DB testleri için çalışan bir Postgres gerekir)
uv run pytest -m "not integration"     # sadece DB gerektirmeyenler
uv run ruff check . && uv run ruff format --check .
```

- **`test_sql_validator.py`:**
  - İzinli SELECT ve CTE'ler;
  - çoklu statement, DML ve DDL;
  - yasaklı şema ve fonksiyonlar;
  - yorum içine gizlenmiş komutlar;
  - büyük/küçük harf oyunları;
  - `LIMIT` ekleme.
- **`test_db_security.py`:**
  - `agent_reader`'ın `INSERT`, `DROP`, `TRUNCATE` denemeleri **Postgres tarafından** reddediliyor;
  - rollerin superuser olmadığı ve timeout'ları doğrulanıyor.
- **`test_mcp_tools.py`:** gerçek MCP istemcisiyle araçlar.
- **`test_few_shot.py` / `test_examples_bank.py`:** pgvector araması (sahte, deterministik embedder ile), örneklerin doğruluğu ve eval sorularına sızmadığı.
- **`test_agent_graph.py` / `test_agent_hitl.py`:** LLM mock'lanarak graf akışı test ediliyor:
  - hata → düzeltme → başarı;
  - onay → yazma;
  - red → yazma yok.
- **`test_hitl_postgres.py`:** bekleyen bir onay, süreç kapatılıp yeniden açıldıktan sonra devam ettirilebiliyor.
- **API, UI ve Langfuse testleri:** sahte LLM/DB ve bellek içi OTel exporter kullanıyor. Ağ çağrısı yapmıyorlar.

**GitHub Actions** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) iki job'dan oluşuyor:

1. **`ruff`:** `ruff check` ve `ruff format --check`.
2. **`pytest`:**
   - Postgres 16 service container'ında `db/init/*.sql` ile şemaları ve rolleri kurar.
   - Sentetik fixture'ın üreticisiyle güncel olduğunu kontrol eder ve fixture'ı yükler.
   - Bütün testleri çalıştırır; DB'ye bağlı testler de dahil, hiçbiri atlanmaz.

## Bileşenler

<details>
<summary><b>Veritabanı rolleri</b></summary>

| Rol | Yetki |
|---|---|
| `agent_reader` | `olist` ve `ops` şemalarında sadece `SELECT`; oturum varsayılanı read-only |
| `agent_writer` | Sadece `ops.escalations` üzerinde `INSERT` (+ sequence `USAGE`, + `id` kolonunda `SELECT`) |
| `agent_state` | Sadece kendi `agent_state` şeması (LangGraph checkpoint tabloları); `olist`/`ops`'a hiç erişimi yok |
| `knowledge` şeması | Few-shot örnekleri: sadece admin yazar, `agent_reader` okur (yalnızca `find_similar_queries` aracı üzerinden; `run_select` bu şemaya erişemez) |
| Hepsi | Superuser değil, `statement_timeout = 5s`, `public` şemasına ve temp tablolara erişim yok |

</details>

<details>
<summary><b>MCP server</b></summary>

Veritabanına erişimin tamamı MCP server üzerinden geçer (resmi MCP Python SDK v2).

| Araç | Tür | Açıklama |
|---|---|---|
| `list_tables` | okuma | Erişilebilir tablolar, açıklamalar, tahmini satır sayıları |
| `describe_table` | okuma | Kolonlar, tipler, semantik açıklamalar, PK, notlar, 3 örnek satır |
| `get_business_definitions` | okuma | İş tanımları (SQL'leriyle), eş anlamlılar, ilişkiler |
| `run_select` | okuma | Doğrulanmış SELECT'i `agent_reader` ile çalıştırır |
| `find_similar_queries` | okuma | Soruya en benzer doğrulanmış soru–SQL örneklerini döner (pgvector, kosinüs benzerliği) |
| `create_escalation` | **yazma** | `ops.escalations`'a kayıt ekler, yeni `id`'yi döner (insan onayı gerekir) |

Resource: `semantic://schema` (`semantic/schema.yaml`).

```bash
uv run python -m ops_sql_agent.mcp_server --transport streamable-http   # :8001/mcp
uv run python -m ops_sql_agent.mcp_server --transport stdio
uv run python scripts/mcp_smoke.py --stdio                                # tüm araçları dene
npx @modelcontextprotocol/inspector uv --directory . run python -m ops_sql_agent.mcp_server
```

Claude Desktop (stdio) için `claude_desktop_config.json` (yolu kendi klasörünle değiştir):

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

</details>

<details>
<summary><b>Agent grafı (LangGraph)</b></summary>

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
- **explore_schema**: LLM ilgili tabloları seçer, seçim semantik katmandaki ilişkilerle tamamlanır. `describe_table` ve `get_business_definitions` ile şema bağlamı kurulur. Few-shot açıksa `find_similar_queries` ile benzer örnekler de alınır: örnekler prompta girer, okudukları tablolar seçime eklenir.
- **generate_sql / fix_sql**: çıktı `{reasoning, sql}` biçiminde. Hata mesajı düzeltmeye girdi olur. En fazla `MAX_SQL_ATTEMPTS` deneme yapılır.
- **answer**: Türkçe cevap yalnızca sonuçtan üretilir ve sayılar doğrulanır.

**İnsan onaylı yazma.** Örnek istek: "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."

1. Aynı SQL döngüsü, etkilenecek siparişleri bulan bir `SELECT` yazar.
2. `propose_action` bir plan hazırlar: sipariş sayısı, `order_id`'ler, kullanılan SQL.
   - Öncelik talepteki ifadelerden çıkarılır: "acil"/"kritik" → high, "düşük öncelik" → low, ikisi de yoksa medium.
   - Zaten eskalasyonu olan siparişler plandan çıkarılır.
3. `human_approval`, `interrupt()` ile durur. Onay `{"approved": true, "approved_by": "..."}` biçiminde olmalı. Pydantic strict modda doğrulanır: `"yes"` ya da `1` geçersizdir ve istek beklemede kalır.
4. `create_escalations` yalnızca onaydan sonra, `agent_writer` rolüyle çalışır. Red edilirse hiçbir şey yazılmaz.

Bekleyen onaylar Postgres checkpointer'da durur. Süreç kapanıp açılsa da kaybolmaz.

```bash
uv run python -m ops_sql_agent.cli "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."
uv run python -m ops_sql_agent.cli --pending <thread_id>
uv run python -m ops_sql_agent.cli --resume <thread_id> --approve --approver ayse
uv run python -m ops_sql_agent.cli --resume <thread_id> --reject --note "yanlış dönem"
```

</details>

<details>
<summary><b>Gözlemlenebilirlik (Langfuse)</b></summary>

`.env`'e `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` ve `LANGFUSE_HOST` (ör. `https://cloud.langfuse.com`) girilirse her agent çalıştırması bir trace olur (Langfuse Python SDK v5):

- **Trace:** `ops-sql-agent.ask` (soru) veya `ops-sql-agent.resume` (onay/red). **Session = `thread_id`**.
- **İçerik:**
  - LangGraph düğümleri;
  - her LLM çağrısı (model, token sayısı, maliyet);
  - her MCP tool çağrısı (`mcp.run_select` vb.).
- **Etiketler:** `api`, `cli`, `eval-run-<tarih>`.

Anahtarlar yoksa tracing kapalıdır ve bir uyarı loglanır. Yerel Ollama modellerinin Langfuse'ta fiyatı yoktur, maliyet 0 görünür.

</details>

## Bilinen sınırlamalar ve sonraki adımlar

**Sınırlamalar**

- **Kimlik doğrulama yok.** API ve UI yalnızca `127.0.0.1`'e açık. `reviewer` adı beyana dayalı; rol bazlı onay yok.
- **Eval küçük.** `semantic` iki kez (%65 ve %60), diğerleri bir kez koşuldu. Ollama sıcaklık 0'da bile tam deterministik değil. 40 soruda bir soru 2,5 puan ediyor, bu yüzden kategori farkları (10'ar soru) kaba gösterge.
- **Yalnızca bir model ölçüldü:** yerel 7B (qwen2). JOIN doğruluğu düşük (few-shot ile %50) ve gecikme yüksek (few-shot ile p50 ~52 sn).
- **Few-shot bankası elle küratörlü** (33 örnek). Örnekler sorulara yeterince yakın değilse model yanlış örneği taklit edebiliyor.
- **Hazır kurulumda yalnızca Ollama paketi var.** Anthropic veya OpenAI için önce `uv add langchain-anthropic` (veya `langchain-openai`) gerekiyor.
- **CI'da eval yok.** Yerel Ollama CI'da çalışmıyor; ücretli bir LLM anahtarıyla 10 soruluk bir alt küme eklenebilir. CI testleri gerçek veri yerine sentetik fixture'la çalışıyor.
- **Yazma kapsamı tek eylemle sınırlı:** sadece eskalasyon kaydı açılabiliyor. Silme ve güncelleme bilinçli olarak yok.

**Sonraki adımlar**

- Daha güçlü bir modelle (ör. Claude veya GPT) aynı eval karşılaştırması.
- Few-shot bankasını onaylanmış cevaplardan büyütmek: kullanıcı "doğru" dediği soru–SQL çiftleri, validator ve sızıntı kontrolünden geçerek bankaya eklenir.
- Few-shot ayarı: benzerlik eşiğini yükseltmek ve sabitleri prompttaki örneklerde yer tutucuyla göstermek (sabit kopyalamayı azaltmak için); embedding'i CPU'da çalıştırıp VRAM yarışını kaldırmak.
- MCP server ve API için token tabanlı kimlik doğrulama, rol bazlı onay.
- Sonuçlardan otomatik grafik (Plotly).

## Veri seti ve lisans

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce): 2016–2018 arası ~100 bin gerçek, anonimleştirilmiş sipariş. Lisansı **CC BY-NC-SA 4.0**.

- Ham CSV'ler repoya **dahil değildir**; `data/raw/` altına indirilmelidir.
- `tests/fixtures/olist_sample/` altındaki dosyalar Olist verisinden türetilmemiştir. Tamamen sentetiktir ve yalnızca aynı şekle sahiptir.
- Demo GIF `scripts/record_demo.py` ile çalışan UI üzerinden otomatik kaydedildi.
