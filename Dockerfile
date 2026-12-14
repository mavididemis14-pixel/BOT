FROM python:3.12-slim

# Не создавать .pyc файлы и выводить логи сразу в stdout без буферизации
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Сначала ставим зависимости (для кэширования слоёв Docker)
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# Копируем код бота
COPY kaspi_bot.py .

# Запускаем от непривилегированного пользователя
RUN useradd --create-home --shell /bin/bash botuser
USER botuser

CMD ["python", "kaspi_bot.py"]