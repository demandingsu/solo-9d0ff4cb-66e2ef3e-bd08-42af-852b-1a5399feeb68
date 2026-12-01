#!/bin/sh
set -e

# 首次启动由 Flask 自动建表并写入演示账号；数据库在挂载卷中，幂等执行
exec gunicorn --bind 0.0.0.0:8000 --workers 2 --timeout 30 wsgi:app
