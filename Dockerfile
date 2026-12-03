FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 HL_HOST=0.0.0.0 HL_PORT=8000

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY app.py ./
COPY hl ./hl
COPY db ./db
COPY templates ./templates
COPY static ./static
COPY tools ./tools

# 镜像里不带任何数据：账户、登录用户、邮件排程、会话密钥全部存外部 PostgreSQL。
# 四类连接（数据库 / 缓存 / 队列 / SMTP）都用环境变量或挂载 config.env 传入：
#   --env-file ./config.env
# 或单给数据库：
#   -e HL_DATABASE_URL=postgresql://user:pass@db-host:5432/hyperliquid
# 首次打开页面会进入初始化页创建管理员；配了 HL_SMTP_* 时 SMTP 由配置文件接管，页面只读。
EXPOSE 8000
CMD ["gunicorn", "-w", "4", "-k", "gthread", "--threads", "8", "-b", "0.0.0.0:8000", "app:app"]
