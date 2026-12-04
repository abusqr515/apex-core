"""ShadowRunner: تعديل في git worktree معزول + اختبار إلزامي + تراجع لحظي عند أي فشل."""
import os
import shutil
import subprocess
import tempfile


class ShadowError(Exception):
    pass


class ShadowRunner:
    def __init__(self, repo_dir, run_tests_cmd=None, timeout=120):
        self.repo_dir = os.path.abspath(repo_dir)
        self.tests_cmd = run_tests_cmd
        self.timeout = timeout
        self._tmp = None
        self.worktree = None
        self.branch = None
        self.active = False

    def start(self):
        if not os.path.isdir(os.path.join(self.repo_dir, ".git")):
            raise ShadowError("repo مش git: %s" % self.repo_dir)
        self._tmp = tempfile.mkdtemp(prefix="apex-shadow-")
        self.branch = "shadow-%d" % os.getpid()
        self.worktree = os.path.join(self._tmp, "wt")
        subprocess.run(["git", "-C", self.repo_dir, "worktree", "add", "-B", self.branch, self.worktree],
                       check=True, capture_output=True, timeout=60)
        self.active = True
        return self.worktree

    def write(self, rel_path, content):
        if not self.active:
            raise ShadowError("الـworktree مش مفتوح")
        p = os.path.join(self.worktree, rel_path)
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        return p

    def diff(self):
        r = subprocess.run(["git", "-C", self.worktree, "diff", "--stat", "HEAD"], capture_output=True, text=True)
        return r.stdout.strip()

    def run_tests(self, cmd=None):
        cmd = cmd or self.tests_cmd
        if not cmd:
            return {"ok": True, "skipped": True, "output": ""}
        r = subprocess.run(cmd, shell=True, cwd=self.worktree, capture_output=True, text=True, timeout=self.timeout)
        return {"ok": r.returncode == 0, "skipped": False, "code": r.returncode,
                "output": (r.stdout + r.stderr)[-2000:]}

    def commit(self, message="shadow: apply"):
        subprocess.run(["git", "-C", self.worktree, "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.worktree, "commit", "-m", message, "--allow-empty"],
                       check=True, capture_output=True)
        return True

    def rollback(self):
        if self.worktree and os.path.isdir(self.worktree):
            subprocess.run(["git", "-C", self.repo_dir, "worktree", "remove", "--force", self.worktree],
                           capture_output=True)
        if self._tmp and os.path.isdir(self._tmp):
            shutil.rmtree(self._tmp, ignore_errors=True)
        self.active = False
        return True

    def apply(self, rel_path, content, test_cmd=None, message="shadow: apply"):
        self.start()
        try:
            self.write(rel_path, content)
            test = self.run_tests(test_cmd)
            if not test["ok"]:
                self.rollback()
                return {"ok": False, "applied": False, "rolled_back": True, "test": test,
                        "diff": "", "reason": "tests_failed"}
            self.commit(message)
            diff = self.diff()
            return {"ok": True, "applied": True, "rolled_back": False, "test": test, "diff": diff}
        except Exception as e:  # noqa: BLE001
            self.rollback()
            return {"ok": False, "applied": False, "rolled_back": True, "error": type(e).__name__}
        finally:
            if self.active:
                self.rollback()
