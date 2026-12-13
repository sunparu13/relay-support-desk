FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home desk
COPY *.py ./
COPY web/ web/
COPY showcase/ showcase/
RUN mkdir -p runs && chown desk runs
USER desk
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
