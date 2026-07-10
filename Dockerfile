# Imagem oficial do Playwright: já vem com o Chromium e tudo que ele precisa.
# A versão bate com o Playwright 1.61.0 usado no projeto.
FROM mcr.microsoft.com/playwright/python:v1.61.0-noble

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

# O servidor (Render/Railway/etc.) define a porta pela variável de ambiente PORT.
CMD ["python", "app.py"]
