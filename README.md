# APEX-OS الهجين (صفر تكلفة، بلا كارت)

التوزيع المعتمد من المالك 12:15:
- Cloudflare: البوابة (Worker) + حالة Durable Object (أقفال، طابور، موافقات) + Cron كل 10 دقايق.
- Render Free: نواة خفيفة (بايثون stdlib فقط، 6 وكلاء، موجّه موديلات، كاش دلالي، قاطع، تسجيل مخفي الأسرار).
- GitHub Actions: Playwright (`playwright.yml`) وأتمتة المتجر (`store_ops.yml`).
- Supabase: الذاكرة الدائمة (`scripts/supabase_schema.sql`).

## ما اتشال من Render وبديله (مفيش ميزة اتحذفت)
| الميزة | كانت | البديل الحالي |
|---|---|---|
| Playwright | Chromium محلي | GitHub Actions workflow_dispatch، النتيجة artifact (غير متزامن) |
| n8n | محلي | `store_ops.yml` على GitHub Actions. **حاليًا بيسجل المهمة فقط (recorded_only)** ومحتاج وصل الـAPIs الحقيقية |
| Redis | محلي | أقفال وطابور وموافقات على Cloudflare DO. لو `REDIS_URL` موجود (مثلا Render Key Value) النواة بتستخدمه |
| Qdrant | محلي، مجموعتين | الكاش الدلالي داخل العملية. الكود يدعم Qdrant بعيد لو `QDRANT_URL` اتضبط. المجموعتان بيتعملوا تلقائيًا وقتها |

## المختبر فعلًا (4 ديسمبر 2026)
| البند | النتيجة | الدليل |
|---|---|---|
| 19 اختبار بايثون (HMAC، استمرارية، قاطع، replan، أقفال، صندوق الظل والرجوع، رفض الناقد، توليد المهارات، كاش، صوت وهمي، تحويل GitHub، drain) | OK | `python3 -m unittest tests.test_core` |
| 13 اختبار Worker في Node (توقيع، مالك، صوت، موافقة بزر مرة واحدة، رفض، سقوط النواة للطابور، keep-alive وتنبيه عند 3 فشل، سر الـwebhook، /id) | PASS | `node tests/worker.test.mjs` |
| توقيع Node يتحقق في بايثون | نجح | المتجه ts=1000 |
| خادم حقيقي على بورت: بدون توقيع 401، موقّع 200، تكرار 401، سر غلط 401، قديم 401 | نجح | `python3 tests/e2e_server.py` |
| ضغط 60 طلب متزامن تحت سقف ذاكرة افتراضية 768MB (`ulimit -v`) | 60 من 60 نجح | نفس السكربت |
| الذاكرة: RSS ساكن 21.8MB، بعد الضغط 24.5MB، الذروة 24.6MB | تحت 512MB | نفس السكربت، من /proc. **الرقم لحالة DRY_RUN بلا نداءات موديل حقيقية. سيتغير قليلًا مع TLS وSupabase** |
| apex-state على Cloudflare حيًا: health، 403 بدون مفتاح، approval approved ثم already_used، lock busy ثم not_owner | نجح | curl 12:13 |
| DO alarm واستمرارية الحالة | نجح سابقًا | تسليم سابق |

## غير مختبر حيًا (بصراحة)
- النواة على Render الحقيقي (مفيش deploy): `Dockerfile.render` و`render.yaml` لم يُبنيا في Docker هنا.
- Supabase: schema والـtriggers والمخزن لم يُجربوا على مشروع حقيقي (مفيش مشروع). الكود مستورد ومختبر على SQLite بنفس الواجهة.
- مسار النص والصوت والموافقة في البوابة المنشورة لم يُجرّب حيًا (محتاج OWNER_USER_ID ونواة)، ولا webhook اتضبط. KV غير مربوط لنقص صلاحية التوكن.
- GitHub Actions: لا repo ولا token موصول. التحويل مختبر بمرسل وهمي فقط. وملف playwright/browse.mjs لم يُشغل.
- الصوت: التحويل عبر Gemini مختبر بمحاكاة، مش بمفتاح حقيقي.
- الموديلات: لا مفاتيح Gemini في الحزمة، النواة DRY_RUN.
- Render Free بيمسح الملفات عند الإيقاف: لو مفيش Supabase، سجل SQLite بيضيع. لازم Supabase في الإنتاج.

## المصادر الرسمية المقروءة اليوم (4 ديسمبر 2026)
- Render Free: https://render.com/docs/free . الخدمة بتتوقف بعد 15 دقيقة بلا طلبات واردة، وبتصحى في نحو دقيقة. 750 ساعة مجانية شهريًا لكل workspace. الملفات مؤقتة. Postgres المجاني بينتهي بعد 30 يوم. Key Value متاح مجانًا. **رقم 512MB RAM جاي من المالك، ولم أجده في هذه الصفحة: محتاج مصدر.**
- Cron كل 10 دقايق من Cloudflare بيبعت طلب وارد قبل مهلة الـ15 دقيقة، ولم أتحقق حيًا من أن Render تعتبره نشاطًا. الصفحة بتقول "أي طلب HTTP وارد". 744 ساعة في شهر 31 يوم تدخل في 750 لو خدمة واحدة بس.
- Supabase: https://supabase.com/docs/guides/platform/free-plan-pausing . المشروع المجاني بيتوقف لو نشاط قاعدة البيانات قليل على 7 أيام. "كام طلب يوميًا يكفي عادةً". الاسترجاع متاح سنة. الـheartbeat كل 60 دقيقة بيكتب في القاعدة فبيحافظ على النشاط (لم يُختبر حيًا).
- GitHub Actions: https://docs.github.com/en/billing/managing-billing-for-your-products/managing-billing-for-github-actions/about-billing-for-github-actions . الـrunners القياسية مجانية في الـrepos العامة. الخاصة لها رصيد شهري مضمّن في خطة Free. المبلغ مكتوب في الصفحة بالدولار ولم أعتمد عليه.
- Qdrant Cloud: https://qdrant.tech/documentation/cloud/create-cluster/ . العنقود المجاني بلا كارت، بيتوقف بعد أسبوع بلا استخدام وبيتحذف بعد 4 أسابيع.
- Cloudflare: limits وDO وD1 وQueues وCron من developers.cloudflare.com (قُرئت في الجولة السابقة، موثقة في ALTERNATIVES.md).
- بخصوص هل keep-alive مسموح: صفحة Render لا تمنعه ولا تذكره صراحةً. الصفحة بتحذر من حركة مرور خارجة عالية جدًا فقط. **لم أجد نصًا صريحًا يسمح: محتاج مصدر.**
- HF Spaces اتشال من التسليم بأمر المالك. لم أتحقق من سعره من مصدر رسمي.

## التشغيل
1. Supabase: نفّذ `scripts/supabase_schema.sql` في SQL Editor.
2. Render: ارفع الحزمة على repo، أنشئ Blueprint من `render.yaml`، واملأ المتغيرات (الأسرار `sync: false`). `PORT=10000`.
3. Cloudflare: `wrangler kv namespace create KV`، حط الـid في `wrangler.toml`، ثم `wrangler secret put` للأسرار المذكورة، ثم `wrangler deploy`، ثم `setWebhook` مع `secret_token`. `state_worker.js` هو نفس `apex-state` المنشور.
4. GitHub: حط `playwright.yml` و`store_ops.yml` و`scripts/browse.mjs` و`scripts/store_ops.py` في الـrepo، وأنشئ token بصلاحية Actions وحطه كمتغير `GITHUB_TOKEN`.
5. `OWNER_USER_ID`: ابعت `/id` للبوت قبل ضبطه، ثم اضبطه.
الأسرار: لا شيء حقيقي في الحزمة.

## عيوب لقيتها في كودي أثناء الاختبار واتصلحت
- D-HYB-032: مولّد المهارات كان بيسمح بـ`import os` (قائمة منع ناقصة). اتحول لقائمة سماح + منع dunder، وفي اختبار.
- D-HYB-033: مخزن SQLite كان بيفشل في الخادم متعدد الخيوط. اتصلح بقفل، والاختبار الحي نجح.
- D-HYB-034: تحت ضغط 60 طلب مع سقف ذاكرة، الخيوط كانت بتفشل (21 من 60 فشلوا). اتحط حد توازي 8 مع 503 بدل الانهيار وحجم stack أصغر. بعد: 60 من 60.
