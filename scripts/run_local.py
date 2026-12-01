"""本机无 Docker 时的本地启动包装（容器内用 gunicorn，无需此文件）。

显式加入第三方库目录，保持 python -I 隔离运行。
"""
import os
import sys

_extra = os.environ.get("ZHIFANG_PYLIB")
if _extra:
    sys.path.insert(0, _extra)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wsgi import app  # noqa: E402

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")))
