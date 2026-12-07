"""Bamboobot: Discord bot that tracks Rhythia match scores."""

try:  # load .env before any module reads its settings
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass
