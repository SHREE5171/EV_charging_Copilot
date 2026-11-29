FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --retries 10 --timeout 60 -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["python", "main.py"]
