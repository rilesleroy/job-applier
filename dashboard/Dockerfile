FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY app.py ./
COPY static_data/queue.json ./static_data/queue.json
COPY static/screenshots/ ./static/screenshots/
RUN useradd -r -u 10001 appuser && chown -R appuser /app
USER appuser
EXPOSE 8080
CMD ["python", "app.py"]
