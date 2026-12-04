# النشر بلا بطاقة: أين تضع المفاتيح المجانية

كل الخدمات هنا على باقات مجانية بلا بطاقة. المفاتيح تتحط كمتغيرات بيئة على Render (Dashboard، الخدمة apex-core، تبويب Environment). لا تكتبها في الكود ولا في المستودع.

| المتغير | المصدر | ملاحظة |
|---|---|---|
| GEMINI_KEYS | Google AI Studio (aistudio.google.com) | مفتاح أو أكثر مفصولة بفاصلة |
| GROQ_API_KEY | console.groq.com، API Keys | مجاني بلا بطاقة |
| OPENROUTER_API_KEY | openrouter.ai، Settings، Keys | النماذج المجانية فقط، الرصيد صفر |
| SUPABASE_URL و SUPABASE_SERVICE_KEY | Supabase، Project Settings، API Keys | بدونهم الذاكرة على SQLite مؤقت |
| TG_TOKEN و INTERNAL_HMAC_SECRET و APEX_STATE_URL و APEX_STATE_KEY | موجودة في DEPLOY.md | |

## أسماء النماذج الفعلية (اتحققت من القوائم الحية 2026-12-04)
- Gemini: gemini-3.8-flash، gemini-4-hydrogen، gemini-3.5-flash-lite (موجودة). gemini-4-hydrogen انتهت مهلة 60 ثانية في اختبار حي واحد فلم أضعه في السلسلة الافتراضية.
- Groq: openai/gpt-oss-20b، openai/gpt-oss-120b، qwen/qwen3.8-27b، whisper-large-v3 (موجودة).
- OpenRouter: الاسم الفعلي nvidia/nemotron-3-ultra-550b-a55b:free وgoogle/gemma-4-31b-it:free والموجّه openrouter/free. الاسمان nvidia/nemotron-3-ultra وgoogle/gemma-4-31b غير موجودين بهذا الشكل.

## الحدود
- 50 طلبًا يوميًا لـOpenRouter و1000 لـGroq: حدود حراسة من المالك، مطبّقة في الكود. حدود المزودين الرسمية نفسها «محتاج مصدر».
- النشر على Render يدوي (Manual Deploy، Deploy latest commit) لأن المستودع عام بلا webhook.
- الكاش الدلالي داخل العملية فقط: يضيع عند إعادة تشغيل Render.
