"""APEX-OS الهجين: بوابة Cloudflare + نواة على حاوية + ذاكرة Supabase. صفر إنفاق، بلا بطاقة."""
__version__ = "2.0.0"

# Cloudflare يرفض User-Agent الافتراضي لبايثون (403). نحدد هوية واضحة لكل الطلبات الخارجية.
import urllib.request as _ur
_op = _ur.build_opener()
_op.addheaders = [("User-Agent", "apex-core/" + __version__)]
_ur.install_opener(_op)
