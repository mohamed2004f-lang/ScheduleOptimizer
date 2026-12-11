#!/bin/sh
set -e
echo "Applying Alembic migrations (PostgreSQL)..."
alembic upgrade head
echo "Starting gunicorn..."
# threads=8: يخدم رفعاً متوازياً لعدة أساتذة (قطع متزامنة) دون اختناق سريع
exec gunicorn --bind 0.0.0.0:5000 --workers 2 --threads 8 --timeout 300 wsgi:application
