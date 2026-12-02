FROM python:3.12-slim AS lexicon

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
COPY motus/__init__.py motus/game.py motus/lexicon.py ./motus/
COPY scripts/generate_dictionary.py ./scripts/
COPY words/inclusions.tsv words/exclusions.txt words/exclusions-quotidien.txt \
     words/emprunts.txt words/emprunts-usuels.txt ./words/
RUN python -m scripts.generate_dictionary

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Paris
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 motus \
    && useradd --uid 10001 --gid 10001 --no-create-home motus \
    && install -d -o motus -g motus /app/data

COPY motus/ ./motus/
COPY --from=lexicon --chown=motus:motus /app/words/lexique.json.gz ./words/
COPY words/LICENSE.md words/exclusions-quotidien.txt ./words/
RUN chmod -R u=rwX,go=rX /app/motus /app/words

USER motus
RUN python -c "from motus.bot import MotusBot"
CMD ["python", "-m", "motus"]
