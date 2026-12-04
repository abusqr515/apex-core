# دليل النشر خطوة بخطوة (المطلوب من المالك: حسابين بس)

الحالة الآن: بوابة Cloudflare منشورة `https://apex-gateway.2ldolar7.workers.dev` (اختبرت حيًا: /health و403 بدون سر الـwebhook و404، ومتجاهلة أي مستخدم لحد ضبط OWNER_USER_ID). النواة غير منشورة. CORE_URL حاليًا placeholder.
كل الأسرار اللي تحتاج توليد اتولدت وحُفظت عندي ولا تُعرض: `INTERNAL_HMAC_SECRET` و`TG_WEBHOOK_SECRET` و`APEX_KEY`.

## أ. Supabase (المالك: يعمل حساب ومشروع بس)
1. supabase.com، أنشئ مشروع مجاني. بلا كارت (حسب الصفحة الرسمية، لم أختبر إنشاء الحساب).
2. أخبرني فقط باسم المشروع. المفاتيح تُجمع برابط vault، ما تتبعتش في الشات.
3. SQL Editor: الصق `scripts/supabase_schema.sql` وشغّله.
4. بعد التشغيل: اختبار الـtrigger: `update audit_events set action='x'` لازم يرفض (مطلوب قبل إعلان النجاح).

## ب. Render
1. render.com، حساب مجاني، اربط GitHub.
2. ارفع محتوى `apex-hybrid/` في repo (يفضّل عام ليكون Actions مجانيًا حسب صفحة GitHub).
3. New، Blueprint، اختر الـrepo. `render.yaml` فيه كل شيء. خطة free.
4. المتغيرات (sync: false): `INTERNAL_HMAC_SECRET` (اطلبها مني، نفس قيمة البوابة)، `SUPABASE_URL`، `SUPABASE_SERVICE_KEY`، `GEMINI_KEYS`، `APEX_STATE_URL=https://apex-state.2ldolar7.workers.dev`، `APEX_STATE_KEY`، `GITHUB_REPO`، `GITHUB_TOKEN`، `TG_TOKEN`، `ALERT_CHAT_ID`.
5. بعد النشر: `GET https://<service>.onrender.com/healthz` لازم يرجع ok=true. أول طلب بعد توقف بياخد نحو دقيقة (من صفحة Render).

## ج. ربط البوابة (أنا أعملها بعد 1 و2)
1. ضبط `CORE_URL` على رابط Render عبر Cloudflare API.
2. `OWNER_USER_ID`: المالك يبعت `/id` للبوت. لو البوت دا هو نفس bell، ما اتحولش الـwebhook لحد أمرك.
3. `setWebhook` على `/telegram` مع `secret_token`. ده بيشيل webhook البوت الحالي، فمش هعمله بدون أمر صريح.
4. تأكد: رسالة نص، رسالة صوت، أمر حساس بزر موافقة، وتحقق إن زر الموافقة التاني يرد "اتستخدمت".

## د. GitHub Actions
1. Fine-grained token: صلاحية Actions (read/write) على الـrepo فقط.
2. يتحط كـ`GITHUB_TOKEN` في Render عبر رابط vault.
3. اختبار: `workflow_dispatch` يدوي لـ playwright.yml بـurl تجريبي.

## ملاحظات
- KV: توكن Cloudflare الحالي ما عندوش صلاحية KV (خطأ Authentication error 10000)، فالبوابة بتسجل صحة النواة على Durable Object بدل KV. الموافقات أصلًا على الـDO وهي ذرية. لو عايز KV فعلًا: توكن بصلاحية Workers KV Storage Edit.
- Cron كل 10 دقايق شغال من الآن. بيسجل فشل النواة لحد ما يتحدد CORE_URL.
