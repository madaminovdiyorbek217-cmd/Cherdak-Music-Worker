FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py hosted.py ./
USER 10001:10001
ENV PYTHONUNBUFFERED=1
EXPOSE 10000
CMD ["python", "hosted.py"]
