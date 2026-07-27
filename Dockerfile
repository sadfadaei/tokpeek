FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY tokpeek ./tokpeek
RUN pip install --no-cache-dir .
ENV TOKPEEK_DB=/data/tokpeek.db
VOLUME /data
EXPOSE 8787
CMD ["tokpeek", "serve", "--host", "0.0.0.0", "--port", "8787"]
