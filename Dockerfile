FROM python:3.12-slim
WORKDIR /app
COPY server.py web.py index.html ./
ENV CHAT_PORT=5000
ENV PORT=8080
EXPOSE 5000 8080
CMD ["python", "-u", "web.py"]