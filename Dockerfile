FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY evaluation.html evaluate.py access.py sandbox.py register.py login.html prod-ca-2021.crt hosted.py cloud.py currency_evidence.py submissions.py team.py investigator.py resolution.py sheets_sync.py desk.html intelligence.py desk.py verify.py reconcile.py mail_image.py reader.py web.py index.html ./
RUN mkdir -p /app/data/gemini && chown -R 65534:65534 /app/data
USER 65534
ENV PORT=8080
EXPOSE 8080
CMD ["sh","-c","exec gunicorn --no-control-socket -w 1 --threads 4 --timeout 600 --worker-tmp-dir /tmp --bind 0.0.0.0:$PORT 'hosted:create()'"]

