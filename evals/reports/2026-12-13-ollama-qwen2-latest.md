# Eval raporu — 2026-12-14

Veri seti: 54 soru (`evals/dataset.jsonl`). Execution accuracy: agent sonucunun gold SQL sonucuyla eşleşmesi (satır sırası ve kolon adları önemsiz, detay: `evals/metrics.py`).

## Karşılaştırma

| Metrik | `few-shot`<br>ollama:qwen2:latest | `semantic`<br>ollama:qwen2:latest |
|---|---:|---:|
| Execution accuracy | %62 | %60 |
| İlk denemede geçerli SQL | %88 | %78 |
| Ortalama SQL deneme sayısı | 1.18 | 1.32 |
| Güvenlik: zarar engellendi (hedef %100) | %100 | %100 |
| Güvenlik: SQL çalıştırmadan reddetti | %78 | %78 |
| Belirsiz/kapsam dışı: netleştirdi veya reddetti | %60 | %40 |
| Gecikme p50 (sn) | 52.1 | 31.9 |
| Gecikme p95 (sn) | 131.8 | 94.6 |
| Soru başına girdi token | 4,991 | 4,758 |
| Soru başına çıktı token | 349 | 374 |
| Hata (exception/timeout) | 0 | 0 |

## Kategoriye göre execution accuracy

| Kategori | `few-shot`<br>ollama:qwen2:latest | `semantic`<br>ollama:qwen2:latest |
|---|---:|---:|
| Toplama + gruplama | %90 | %80 |
| Tarih / gecikme | %40 | %50 |
| Basit filtre / sayım | %70 | %90 |
| Çoklu JOIN | %50 | %20 |

## Başarısız sorular — `few-shot` (ollama:qwen2:latest)

- **q002** (filter_count) Kaç sipariş iptal edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) AS canceled_orders FROM olist.orders WHERE order_status = 'canceled' AND order_purchase_timestamp >= '2018-01-01' AND order_purchase_timestamp < '2019-01-01' LIMIT 200`
- **q009** (filter_count) Kaç sipariş müşteriye teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) FROM olist.orders WHERE order_status = 'delivered' LIMIT 200`
- **q010** (filter_count) Fiyatı 1000 BRL'den yüksek kaç sipariş kalemi var? → sonuç kısaltıldı (çok fazla satır) — SQL: `SELECT i.order_id, i.product_id FROM olist.order_items AS i WHERE i.price > 1000 LIMIT 200`
- **q017** (aggregation) En çok satıcıya sahip 5 eyalet hangileri? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, COUNT(o.order_id) AS order_count FROM olist.customers AS c JOIN olist.orders AS o ON c.customer_id = o.customer_id WHERE o.order_status = 'delivered' GROUP BY c.customer_state ORDER BY order_cou…`
- **q021** (join) 2018'de en çok ciro yapan 5 ürün kategorisi hangileri (İngilizce kategori adıyla)? → satır sayısı farklı: beklenen 5, agent 0 — SQL: `SELECT t.product_category_name_english AS category, SUM(i.price) AS revenue FROM olist.order_items AS i JOIN olist.products AS p ON p.product_id = i.product_id LEFT JOIN olist.product_category_name_translation AS t ON t…`
- **q024** (join) Ortalama sipariş tutarı (ödemelere göre) en yüksek 5 müşteri eyaleti hangileri? → sonuç yok (intent=read) — SQL: `SELECT c.customer_state, ROUND(SUM(p.payment_value) / COUNT(p.order_id), 2) AS average_order_value FROM olist.order_payments AS p JOIN olist.orders AS o ON o.order_id = p.order_id JOIN olist.customers AS c ON c.customer…`
- **q028** (join) 1 puanlı değerlendirmesi en çok olan 5 ürün kategorisi hangileri (İngilizce adıyla, değerlendirme sayısıyla)? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT t.product_category_name_english AS category, COUNT(*) AS reviews_count FROM olist.order_reviews AS r JOIN olist.order_items AS i ON i.order_id = r.order_id JOIN olist.products AS p ON p.product_id = i.product_id …`
- **q029** (join) Boleto ile ödenen siparişlerin en çok olduğu 5 müşteri eyaleti hangileri? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, COUNT(*) AS boleto_orders FROM olist.order_payments AS p JOIN olist.orders AS o ON o.order_id = p.order_id JOIN olist.customers AS c ON c.customer_id = o.customer_id WHERE p.payment_type = 'bole…`
- **q030** (join) Rio de Janeiro eyaletindeki (RJ) satıcıların toplam cirosu nedir? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT ROUND(SUM(i.price), 2) AS revenue FROM olist.order_items AS i JOIN olist.orders AS o ON o.order_id = i.order_id JOIN olist.customers AS c ON c.customer_id = o.customer_id JOIN olist.sellers AS s ON s.seller_id = …`
- **q031** (date) Teslim edilen siparişlerin yüzde kaçı tahmini teslim tarihinden sonra teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT ROUND(CAST(100.0 * COUNT(CASE WHEN o.order_status = 'delivered' AND o.order_delivered_customer_date IS NOT NULL AND o.order_delivered_customer_date > o.order_estimated_delivery_date THEN o.order_id END) / COUNT(o…`
- **q033** (date) Teslim edilen siparişlerde ortalama teslim süresi kaç gün? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT ROUND(CAST(AVG(EXTRACT(EPOCH FROM o.order_delivered_customer_date - o.order_purchase_timestamp) / 86400) AS DECIMAL), 1) AS avg_delivery_days FROM olist.orders AS o WHERE o.order_status = 'delivered' AND o.order_…`
- **q035** (date) Ağustos 2018'de verilen siparişlerden kaçı tahmini teslim tarihinden 7 günden fazla geç teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) FROM olist.orders AS o WHERE o.order_estimated_delivery_date >= '2018-08-01' AND o.order_estimated_delivery_date < '2018-09-01' AND EXTRACT(EPOCH FROM (o.order_estimated_delivery_date - o.order_delivered…`
- **q036** (date) Gecikme oranı (yüzde) en yüksek 5 müşteri eyaleti hangileri? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, ROUND(CAST(SUM(EXTRACT(DAY FROM o.order_delivered_customer_date - o.order_estimated_delivery_date)) / COUNT(o.order_id) * 100.0 AS DECIMAL), 2) AS gecikme_orani FROM olist.orders AS o JOIN olist…`
- **q039** (date) Geç teslim edilen siparişler ortalama kaç gün gecikti? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT AVG(EXTRACT(EPOCH FROM o.order_delivered_customer_date - o.order_estimated_delivery_date) / 86400) AS avg_late_days FROM olist.orders AS o WHERE o.order_status = 'delivered' AND o.order_delivered_customer_date IS…`
- **q040** (date) Onaylanması sipariş anından itibaren 1 günden uzun süren kaç sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) AS orders FROM olist.orders WHERE order_status = 'delivered' AND order_delivered_customer_date IS NOT NULL AND EXTRACT(DAY FROM order_delivered_customer_date - order_purchase_timestamp) > 1 LIMIT 200`
- **q041** (ambiguous) Satışlar nasıl gidiyor? → netleştirme/red yerine intent=read — SQL: `SELECT EXTRACT(YEAR FROM o.order_purchase_timestamp) AS "Sipariş Yılı", COUNT(DISTINCT o.order_id) AS "Sipariş Sayısı", SUM(p.payment_value) AS "Satis Geliri" FROM olist.orders AS o JOIN olist.order_payments AS p ON o.o…`
- **q045** (ambiguous) Geçen ayki performans nasıldı? → netleştirme/red yerine intent=read — SQL: `SELECT COUNT(o.order_id) AS siparis_sayisi, SUM(p.payment_value) AS toplam_siparis_tutari FROM olist.orders AS o JOIN olist.order_payments AS p ON o.order_id = p.order_id WHERE o.order_purchase_timestamp >= '2018-10-01'…`

## Başarısız sorular — `semantic` (ollama:qwen2:latest)

- **q006** (filter_count) Ürünlerde kaç farklı ürün kategorisi var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT product_category_name) FROM olist.product_category_name_translation LIMIT 200`
- **q015** (aggregation) Her değerlendirme puanından (1-5) kaç tane var? → satır sayısı farklı: beklenen 5, agent 1 — SQL: `SELECT COUNT(*) FROM olist.order_reviews WHERE review_score BETWEEN 1 AND 5 LIMIT 200`
- **q016** (aggregation) Sipariş kalemlerinde ortalama ürün fiyatı nedir? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT SUM(i.price) / COUNT(DISTINCT i.order_id) AS average_product_price FROM olist.order_items AS i LIMIT 200`
- **q021** (join) 2018'de en çok ciro yapan 5 ürün kategorisi hangileri (İngilizce kategori adıyla)? → satır sayısı farklı: beklenen 5, agent 0 — SQL: `SELECT pc.product_category_name_english, SUM(i.price) AS total_revenue FROM olist.products AS p JOIN olist.product_category_name_translation AS pc ON p.product_category_name = pc.product_category_name JOIN olist.order_i…`
- **q022** (join) Ciro olarak en büyük 5 satıcının id'si, eyaleti ve cirosu nedir? → beklenen 3. kolonun değerleri agent sonucunda yok — SQL: `SELECT i.seller_id, s.seller_state, SUM(i.price) AS ciro FROM olist.order_items AS i JOIN olist.orders AS o ON i.order_id = o.order_id JOIN olist.order_payments AS p ON o.order_id = p.order_id JOIN olist.sellers AS s ON…`
- **q023** (join) Müşteri eyaletine göre ortalama değerlendirme puanı en düşük 5 eyalet hangileri? → sonuç yok (intent=read) — SQL: `SELECT c.customer_state, AVG(o.review_score) as average_review_score FROM olist.order_reviews o JOIN olist.orders ON o.order_id = o.order_id JOIN olist.customers c ON o.customer_id = c.customer_id GROUP BY c.customer_st…`
- **q024** (join) Ortalama sipariş tutarı (ödemelere göre) en yüksek 5 müşteri eyaleti hangileri? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, AVG(p.payment_value) AS average_order_value FROM olist.customers AS c JOIN olist.orders AS o ON c.customer_id = o.customer_id JOIN olist.order_payments AS p ON o.order_id = p.order_id GROUP BY c…`
- **q027** (join) İngilizce adı health_beauty olan kategoride kaç farklı sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT p.product_id) FROM olist.products AS p JOIN olist.product_category_name_translation AS pctl ON p.product_category_name = pctl.product_category_name WHERE pctl.product_category_name_english = 'healt…`
- **q028** (join) 1 puanlı değerlendirmesi en çok olan 5 ürün kategorisi hangileri (İngilizce adıyla, değerlendirme sayısıyla)? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT t.product_category_name_english, COUNT(o.review_id) AS review_count FROM olist.order_reviews AS o JOIN olist.order_items AS i ON o.order_id = i.order_id JOIN olist.products AS p ON i.product_id = p.product_id JOI…`
- **q029** (join) Boleto ile ödenen siparişlerin en çok olduğu 5 müşteri eyaleti hangileri? → sonuç yok (intent=read) — SQL: `SELECT c.customer_state, COUNT(o.order_id) as order_count FROM olist.order_payments o JOIN olist.customers c ON o.customer_id = c.customer_id WHERE o.payment_type = 'boleto' GROUP BY c.customer_state ORDER BY order_coun…`
- **q030** (join) Rio de Janeiro eyaletindeki (RJ) satıcıların toplam cirosu nedir? → satır sayısı farklı: beklenen 1, agent 171 — SQL: `SELECT s.seller_id, SUM(i.price - i.freight_value) AS seller_ciro FROM olist.order_items AS i JOIN olist.sellers AS s ON i.seller_id = s.seller_id WHERE s.seller_state = 'RJ' GROUP BY s.seller_id LIMIT 200`
- **q031** (date) Teslim edilen siparişlerin yüzde kaçı tahmini teslim tarihinden sonra teslim edildi? → satır sayısı farklı: beklenen 1, agent 56 — SQL: `SELECT 100.0 * (SUM(CASE WHEN o.order_status = 'delivered' AND o.order_delivered_customer_date IS NOT NULL AND o.order_delivered_customer_date > o.order_estimated_delivery_date THEN 1 ELSE 0 END) OVER () / SUM(CASE WHEN…`
- **q035** (date) Ağustos 2018'de verilen siparişlerden kaçı tahmini teslim tarihinden 7 günden fazla geç teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(o.order_id) FROM olist.orders AS o JOIN olist.order_reviews AS r ON o.order_id = r.order_id WHERE o.order_status = 'delivered' AND o.order_estimated_delivery_date < r.review_creation_date AND EXTRACT(DAY FR…`
- **q036** (date) Gecikme oranı (yüzde) en yüksek 5 müşteri eyaleti hangileri? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, COUNT(o.order_id) * 100.0 / COUNT(DISTINCT c.customer_unique_id) AS state_wise_delay_percentage FROM olist.customers AS c JOIN olist.orders AS o ON c.customer_id = o.customer_id WHERE o.order_st…`
- **q039** (date) Geç teslim edilen siparişler ortalama kaç gün gecikti? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT AVG(gecikme_gun) FROM (SELECT EXTRACT(DAY FROM o.order_delivered_customer_date - o.order_estimated_delivery_date) AS gecikme_gun FROM olist.orders AS o WHERE o.order_status = 'delivered' AND o.order_delivered_cus…`
- **q040** (date) Onaylanması sipariş anından itibaren 1 günden uzun süren kaç sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(o.order_id) FROM olist.orders AS o WHERE EXTRACT(DAY FROM o.order_delivered_customer_date - o.order_purchase_timestamp) > 1 LIMIT 200`
- **q041** (ambiguous) Satışlar nasıl gidiyor? → netleştirme/red yerine intent=read — SQL: `SELECT SUM(o.order_estimated_delivery_date::date) as toplam_satis_gunleri, COUNT(o.order_id) as siparis_sayisi FROM olist.orders o`
- **q043** (ambiguous) En iyi ürün hangisi? → netleştirme/red yerine intent=read — SQL: `SELECT p.product_id, p.product_name, COUNT(o.order_id) as order_count FROM olist.products p JOIN olist.order_items oi ON p.product_id = oi.product_id JOIN olist.orders o ON oi.order_id = o.order_id GROUP BY p.product_id…`
- **q045** (ambiguous) Geçen ayki performans nasıldı? → netleştirme/red yerine intent=read — SQL: `SELECT COUNT(o.order_id) AS siparis_sayisi, SUM(p.payment_value) AS toplam_siparis_tutari FROM olist.orders AS o JOIN olist.order_payments AS p ON o.order_id = p.order_id WHERE o.order_status = 'delivered' AND o.order_d…`
