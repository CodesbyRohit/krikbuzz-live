FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 10001 /data
COPY server.py .
COPY public public
ENV DB=/data/match.db
USER 10001
EXPOSE 8080
CMD ["python","server.py"]
