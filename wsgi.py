"""Gunicorn / flask 启动入口。"""
import os

from app import create_app

app = create_app(database=os.environ.get("DATABASE_PATH"))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=False)
