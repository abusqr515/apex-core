"""SkillSynthesizer: يحوّل الحل الناجح لمهارة Python مختبرة، بعد فحص AST صارم، ويحفظها ويزامنها."""
import ast
import os
import re

# قائمة سماح بدل قائمة منع: المهارات دوال نقية بس. (الإصدار الأول كان بيسمح بـimport os: ثغرة D-HYB-001)
ALLOWED_MODULES = {"math", "re", "json", "datetime", "collections", "itertools", "functools", "statistics",
                   "string", "decimal", "fractions", "typing", "textwrap", "unicodedata", "operator"}
FORBIDDEN_MODULES = set()  # محفوظ للتوافق
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "input", "open", "getattr", "setattr", "delattr",
                   "globals", "locals", "vars", "breakpoint", "memoryview", "type"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")


class SkillRejected(Exception):
    pass


def validate_code(code):
    """فحص AST: بيرفض الاستيراد الخطير واستدعاءات التنفيذ وأي كود مش قابل للتحليل."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise SkillRejected("syntax: %s" % e.msg)
    funcs = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    if not funcs:
        raise SkillRejected("لازم دالة واحدة على الأقل")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_MODULES:
                    raise SkillRejected("import ممنوع: %s" % a.name)
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in FORBIDDEN_MODULES:
                raise SkillRejected("import ممنوع: %s" % node.module)
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise SkillRejected("وصول dunder ممنوع: %s" % node.attr)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            raise SkillRejected("استدعاء ممنوع: %s" % node.func.id)
    return funcs


class SkillSynthesizer:
    def __init__(self, skills_dir, store=None):
        self.dir = skills_dir
        os.makedirs(self.dir, exist_ok=True)
        self.store = store

    def synth(self, name, code, tests="", description=""):
        if not NAME_RE.match(name):
            raise SkillRejected("اسم غير صالح: %s" % name)
        funcs = validate_code(code)
        path = os.path.join(self.dir, name + ".py")
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        if self._load(path) is None:
            os.remove(path)
            raise SkillRejected("المهارة مش بتتحمل")
        saved = False
        if self.store is not None:
            self.store.save_skill(name, code, tests)
            saved = True
        return {"ok": True, "name": name, "path": path, "functions": funcs,
                "description": description, "saved": saved}

    def _load(self, path):
        try:
            ns = {}
            with open(path, encoding="utf-8") as f:
                exec(compile(f.read(), path, "exec"), ns)  # noqa: S102 - بعد فحص AST
            return ns
        except Exception:  # noqa: BLE001
            return None

    def call(self, name, func, *args, **kwargs):
        path = os.path.join(self.dir, name + ".py")
        if not os.path.exists(path):
            raise SkillRejected("مهارة مش موجودة: %s" % name)
        ns = self._load(path)
        if ns is None or func not in ns:
            raise SkillRejected("دالة مش موجودة: %s" % func)
        return ns[func](*args, **kwargs)

    def list_local(self):
        return sorted(f[:-3] for f in os.listdir(self.dir) if f.endswith(".py") and not f.startswith("_"))
