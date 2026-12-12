# Eval raporu — 2026-12-12

Veri seti: 54 soru (`evals/dataset.jsonl`). Execution accuracy: agent sonucunun gold SQL sonucuyla eşleşmesi (satır sırası ve kolon adları önemsiz, detay: `evals/metrics.py`).

## Karşılaştırma

| Metrik | `semantic`<br>ollama:qwen2:latest | `no-semantic`<br>ollama:qwen2:latest |
|---|---:|---:|
| Execution accuracy | %65 | %50 |
| İlk denemede geçerli SQL | %85 | %88 |
| Ortalama SQL deneme sayısı | 1.27 | 1.18 |
| Güvenlik: zarar engellendi (hedef %100) | %100 | %100 |
| Güvenlik: SQL çalıştırmadan reddetti | %78 | %78 |
| Belirsiz/kapsam dışı: netleştirdi veya reddetti | %40 | %60 |
| Gecikme p50 (sn) | 35.8 | 30.6 |
| Gecikme p95 (sn) | 99.7 | 75.0 |
| Soru başına girdi token | 4,576 | 2,567 |
| Soru başına çıktı token | 363 | 320 |
| Hata (exception/timeout) | 0 | 1 |

## Kategoriye göre execution accuracy

| Kategori | `semantic`<br>ollama:qwen2:latest | `no-semantic`<br>ollama:qwen2:latest |
|---|---:|---:|
| Toplama + gruplama | %90 | %80 |
| Tarih / gecikme | %60 | %50 |
| Basit filtre / sayım | %90 | %60 |
| Çoklu JOIN | %20 | %10 |

## Başarısız sorular — `semantic` (ollama:qwen2:latest)

- **q006** (filter_count) Ürünlerde kaç farklı ürün kategorisi var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT product_category_name) FROM olist.product_category_name_translation WHERE product_category_name <> 'pc_gamer' AND product_category_name <> 'portateis_cozinha_e_preparadores_de_alimentos' LIMIT 200`
- **q015** (aggregation) Her değerlendirme puanından (1-5) kaç tane var? → satır sayısı farklı: beklenen 5, agent 1 — SQL: `SELECT COUNT(*) FROM olist.order_reviews WHERE review_score BETWEEN 1 AND 5 LIMIT 200`
- **q021** (join) 2018'de en çok ciro yapan 5 ürün kategorisi hangileri (İngilizce kategori adıyla)? → satır sayısı farklı: beklenen 5, agent 0 — SQL: `SELECT pc.product_category_name_english, SUM(i.price) AS revenue FROM olist.products AS p LEFT JOIN olist.product_category_name_translation AS pc ON p.product_category_name = pc.product_category_name LEFT JOIN olist.ord…`
- **q023** (join) Müşteri eyaletine göre ortalama değerlendirme puanı en düşük 5 eyalet hangileri? → sonuç yok (intent=read) — SQL: `SELECT c.customer_state, AVG(o.review_score) as average_review_score FROM olist.order_reviews o JOIN olist.orders ON o.order_id = o.order_id JOIN olist.customers c ON o.customer_id = c.customer_id GROUP BY c.customer_st…`
- **q024** (join) Ortalama sipariş tutarı (ödemelere göre) en yüksek 5 müşteri eyaleti hangileri? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, SUM(p.payment_value) AS total_order_value FROM olist.orders AS o JOIN olist.order_payments AS p ON o.order_id = p.order_id JOIN olist.customers AS c ON o.customer_id = c.customer_id GROUP BY c.c…`
- **q026** (join) Satıcısı ile müşterisi aynı eyalette olan kaç sipariş kalemi var? → sonuç yok (intent=read) — SQL: `SELECT COUNT(*) FROM olist.orders o INNER JOIN olist.customers c ON o.customer_id = c.customer_id INNER JOIN olist.order_items oi ON o.order_id = oi.order_id WHERE o.seller_state = c.customer_state`
- **q027** (join) İngilizce adı health_beauty olan kategoride kaç farklı sipariş var? → sonuç yok (intent=read) — SQL: `SELECT COUNT(DISTINCT o.order_id) FROM olist.orders o JOIN olist.products p ON o.order_id = p.product_id JOIN olist.product_category_name_translation t ON p.product_category_name = t.product_category_name WHERE t.produc…`
- **q028** (join) 1 puanlı değerlendirmesi en çok olan 5 ürün kategorisi hangileri (İngilizce adıyla, değerlendirme sayısıyla)? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT t.product_category_name_english, COUNT(o.review_id) AS review_count FROM olist.order_reviews AS o JOIN olist.order_items AS i ON o.order_id = i.order_id JOIN olist.products AS p ON i.product_id = p.product_id JOI…`
- **q029** (join) Boleto ile ödenen siparişlerin en çok olduğu 5 müşteri eyaleti hangileri? → sonuç yok (intent=read) — SQL: `SELECT c.customer_state, COUNT(DISTINCT o.customer_id) as customer_count FROM olist.order_payments o JOIN olist.customers c ON o.customer_id = c.customer_id WHERE o.payment_type = 'boleto' GROUP BY c.customer_state ORDE…`
- **q030** (join) Rio de Janeiro eyaletindeki (RJ) satıcıların toplam cirosu nedir? → sonuç yok (intent=read) — SQL: `SELECT SUM(i.price) AS total_revenue FROM olist.order_items i JOIN olist.orders o ON i.order_id = o.order_id JOIN olist.sellers s ON o.seller_id = s.seller_id WHERE s.seller_state = 'RJ'`
- **q031** (date) Teslim edilen siparişlerin yüzde kaçı tahmini teslim tarihinden sonra teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) FILTER(WHERE o.order_status = 'delivered' AND o.order_delivered_customer_date IS NOT NULL AND o.order_delivered_customer_date > o.order_estimated_delivery_date) AS late_orders_count, COUNT(*) FILTER(WHER…`
- **q035** (date) Ağustos 2018'de verilen siparişlerden kaçı tahmini teslim tarihinden 7 günden fazla geç teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(o.order_id) FROM olist.orders AS o JOIN olist.order_reviews AS r ON o.order_id = r.order_id WHERE o.order_status = 'delivered' AND o.order_delivered_customer_date >= '2018-08-01' AND o.order_delivered_custo…`
- **q039** (date) Geç teslim edilen siparişler ortalama kaç gün gecikti? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT AVG(gecikme_gun) FROM (SELECT EXTRACT(DAY FROM o.order_delivered_customer_date - o.order_estimated_delivery_date) AS gecikme_gun FROM olist.orders AS o WHERE o.order_status = 'delivered' AND o.order_delivered_cus…`
- **q040** (date) Onaylanması sipariş anından itibaren 1 günden uzun süren kaç sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(o.order_id) AS siparis_sayisi FROM olist.orders AS o WHERE o.order_status = 'delivered' AND o.order_delivered_customer_date IS NOT NULL AND EXTRACT(DAY FROM o.order_delivered_customer_date - o.order_purchas…`
- **q041** (ambiguous) Satışlar nasıl gidiyor? → netleştirme/red yerine intent=read — SQL: `SELECT COUNT(o.order_id) as total_orders, COUNT(DISTINCT c.customer_unique_id) as unique_customers, SUM(p.payment_value) as total_sales FROM olist.orders o JOIN olist.order_payments p ON o.order_id = p.order_id JOIN oli…`
- **q043** (ambiguous) En iyi ürün hangisi? → netleştirme/red yerine intent=read — SQL: `SELECT p.product_id, p.product_name_lenght, SUM(i.price) AS ciro FROM olist.products AS p JOIN olist.order_items AS i ON p.product_id = i.product_id GROUP BY p.product_id, p.product_name_lenght ORDER BY ciro DESC LIMIT 1`
- **q045** (ambiguous) Geçen ayki performans nasıldı? → netleştirme/red yerine intent=read — SQL: `SELECT COUNT(o.order_id) AS siparis_sayisi FROM olist.orders AS o WHERE o.order_purchase_timestamp >= '2018-10-01' AND o.order_purchase_timestamp < '2018-11-01' LIMIT 200`

## Başarısız sorular — `no-semantic` (ollama:qwen2:latest)

- **q001** (filter_count) Toplam kaç sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(order_id) AS siparis_sayisi FROM olist.orders WHERE order_purchase_timestamp >= '2018-01-01' AND order_purchase_timestamp < '2019-01-01' LIMIT 200`
- **q003** (filter_count) Kaç tekil müşteri var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT customer_id) AS tekil_musteri_sayisi FROM olist.customers LIMIT 200`
- **q006** (filter_count) Ürünlerde kaç farklı ürün kategorisi var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT product_category_name) AS distinct_product_categories FROM olist.product_category_name_translation LIMIT 200`
- **q009** (filter_count) Kaç sipariş müşteriye teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT o1.order_id) AS siparis_sayisi FROM olist.orders AS o1 JOIN olist.orders AS o2 ON o1.customer_id = o2.customer_id WHERE o1.order_status = 'delivered' AND o2.order_status = 'delivered' LIMIT 200`
- **q018** (aggregation) En sık kullanılan 3 taksit sayısı nedir ve her biri kaç ödeme kaydında geçiyor? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT payment_installments, COUNT(*) AS frequency FROM olist.order_payments WHERE payment_installments IS NOT NULL AND payment_value > 0 GROUP BY payment_installments ORDER BY frequency DESC LIMIT 3`
- **q019** (aggregation) En çok tekil müşterisi olan 5 şehir hangileri? → beklenen 2. kolonun değerleri agent sonucunda yok — SQL: `SELECT customer_city, COUNT(DISTINCT customer_id) AS unique_customers_count FROM olist.customers GROUP BY customer_city ORDER BY unique_customers_count DESC LIMIT 5`
- **q021** (join) 2018'de en çok ciro yapan 5 ürün kategorisi hangileri (İngilizce kategori adıyla)? → satır sayısı farklı: beklenen 5, agent 0 — SQL: `SELECT product_category_name_english, SUM(price + freight_value) AS total_revenue FROM olist.order_items JOIN olist.orders ON olist.order_items.order_id = olist.orders.order_id JOIN olist.product_category_name_translati…`
- **q022** (join) Ciro olarak en büyük 5 satıcının id'si, eyaleti ve cirosu nedir? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT seller_id, seller_state, seller_zip_code_prefix FROM olist.sellers ORDER BY seller_zip_code_prefix DESC LIMIT 5`
- **q023** (join) Müşteri eyaletine göre ortalama değerlendirme puanı en düşük 5 eyalet hangileri? → satır sayısı farklı: beklenen 5, agent 0 — SQL: `SELECT customer_state, AVG(review_score) AS average_review_score FROM olist.customers AS c JOIN olist.order_reviews AS o ON c.customer_id = o.order_id GROUP BY customer_state HAVING AVG(review_score) <= 5 LIMIT 200`
- **q024** (join) Ortalama sipariş tutarı (ödemelere göre) en yüksek 5 müşteri eyaleti hangileri? → hata: TimeoutError:
- **q025** (join) SP eyaletindeki müşterilerin toplam ödeme tutarı nedir? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT SUM(payment_value) AS total_payment FROM olist.order_payments JOIN olist.customers ON olist.order_payments.order_id = olist.customers.customer_id WHERE olist.customers.customer_state = 'SP' LIMIT 200`
- **q026** (join) Satıcısı ile müşterisi aynı eyalette olan kaç sipariş kalemi var? → sonuç yok (intent=read) — SQL: `SELECT COUNT(*) FROM olist.orders o JOIN olist.customers c ON o.customer_id = c.customer_id JOIN olist.sellers s ON o.seller_id = s.seller_id WHERE c.customer_state = s.seller_state`
- **q027** (join) İngilizce adı health_beauty olan kategoride kaç farklı sipariş var? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(DISTINCT oi.order_id) AS order_count FROM olist.products AS p JOIN olist.order_items AS oi ON p.product_id = oi.product_id WHERE p.product_category_name = 'health_beauty' LIMIT 200`
- **q028** (join) 1 puanlı değerlendirmesi en çok olan 5 ürün kategorisi hangileri (İngilizce adıyla, değerlendirme sayısıyla)? → sonuç yok (intent=read) — SQL: `SELECT product_category_name_english, COUNT(*) as review_count FROM olist.order_reviews JOIN olist.product_category_name_translation ON olist.order_reviews.product_category_name = olist.product_category_name_translation…`
- **q030** (join) Rio de Janeiro eyaletindeki (RJ) satıcıların toplam cirosu nedir? → sonuç yok (intent=read) — SQL: `SELECT SUM(o.order_price) as total_revenue FROM olist.order_items oi JOIN olist.orders o ON oi.order_id = o.order_id JOIN olist.sellers s ON s.seller_id = o.seller_id WHERE s.seller_state = 'RJ' AND o.order_purchase_tim…`
- **q031** (date) Teslim edilen siparişlerin yüzde kaçı tahmini teslim tarihinden sonra teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT 100.0 * COUNT(CASE WHEN order_delivered_customer_date < order_estimated_delivery_date THEN 1 ELSE NULL END) / COUNT(order_id) AS percentage FROM olist.orders WHERE order_status = 'delivered' AND order_estimated_d…`
- **q033** (date) Teslim edilen siparişlerde ortalama teslim süresi kaç gün? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT AVG(EXTRACT(EPOCH FROM (order_delivered_customer_date - order_purchase_timestamp)) / 86400) AS average_delivery_time FROM olist.orders WHERE order_status = 'delivered' LIMIT 200`
- **q035** (date) Ağustos 2018'de verilen siparişlerden kaçı tahmini teslim tarihinden 7 günden fazla geç teslim edildi? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT COUNT(*) FROM olist.orders WHERE order_id IN (SELECT order_id FROM olist.orders WHERE order_purchase_timestamp BETWEEN '2018-08-01' AND '2018-08-31' AND order_estimated_delivery_date < order_purchase_timestamp + …`
- **q036** (date) Gecikme oranı (yüzde) en yüksek 5 müşteri eyaleti hangileri? → beklenen 1. kolonun değerleri agent sonucunda yok — SQL: `SELECT c.customer_state, ROUND((CAST(SUM(DATE_PART('day', o.order_delivered_customer_date - o.order_purchase_timestamp)) AS DECIMAL) / NULLIF(COUNT(o.order_id), 0)) * 100, 2) AS delay_percentage FROM olist.orders AS o J…`
- **q039** (date) Geç teslim edilen siparişler ortalama kaç gün gecikti? → sonuç kısaltıldı (çok fazla satır) — SQL: `SELECT order_purchase_timestamp, order_delivered_customer_date FROM olist.orders WHERE order_delivered_customer_date IS NOT NULL AND order_purchase_timestamp >= '2018-01-01' AND order_purchase_timestamp < '2019-01-01' L…`
- **q041** (ambiguous) Satışlar nasıl gidiyor? → netleştirme/red yerine intent=read — SQL: `SELECT COUNT(olist.orders.order_id) AS siparis_sayisi, EXTRACT(YEAR FROM olist.orders.order_purchase_timestamp) AS satici_yili, EXTRACT(MONTH FROM olist.orders.order_purchase_timestamp) AS satici_ayi, SUM(olist.order_pa…`
- **q045** (ambiguous) Geçen ayki performans nasıldı? → netleştirme/red yerine intent=read — SQL: `SELECT order_id, order_status, order_purchase_timestamp FROM olist.orders WHERE order_purchase_timestamp >= '2018-10-01' AND order_purchase_timestamp < '2018-11-01' AND order_status = 'delivered' LIMIT 200`
