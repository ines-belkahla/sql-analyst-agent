import os

from dotenv import load_dotenv


def get_llm():
    from langchain.chat_models import init_chat_model  # imported here: tests run without any provider

    load_dotenv()
    options = {"temperature": 0}
    effort = os.getenv("LLM_REASONING_EFFORT")      # low | medium | high, for models that think (e.g. gpt-oss)
    if effort:
        options["reasoning_effort"] = effort
    return init_chat_model(os.getenv("LLM_MODEL", "openai:gpt-4o-mini"), **options)