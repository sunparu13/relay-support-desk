"""Hosted demo entry point. Never store ticket state in a function's filesystem."""
from app import create_app


def hosted_app(service=None):
    return create_app(service, hosted=True)


app = hosted_app()
