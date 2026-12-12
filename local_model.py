"""Optional local Qwen and Chroma adapters."""
import hashlib
import json
import os
import platform
import random

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from monitoring import record_usage

MAX_INPUT_TOKENS = 8192
MAX_OUTPUT_TOKENS = 2048
DEFAULT_MODEL_PATH = "./models/Qwen3-1.7B"


class InferenceLimitError(ValueError):
    """Raised when input or output exceeds the token budget"""

class ModelOutputError(ValueError):
    """Raised when the model's output is invalid"""

class LocalLLM:
    """
    loads a local LLM model, config model params, and generate JSON output from a prompt
    The input and output token limit are checked.
    """

    def __init__(self, model_path=None, thinking=False, sample=True):
        self.thinking = thinking
        model_path = os.path.expanduser(model_path or DEFAULT_MODEL_PATH)
        self.model_name = os.path.basename(os.path.normpath(model_path))
        if not os.path.isdir(model_path):
            raise FileNotFoundError("Cannot find model folder: " + model_path)
        with open(os.path.join(model_path, "config.json"), encoding="utf-8") as f:
            model_type = json.load(f)["model_type"]
        if model_type not in {"qwen3", "qwen3_5", "qwen3_5_text"}:
            raise ValueError(f"Unsupported model type: {model_type}")
        if not thinking:
            temperature, top_p = 0.7, 0.8
        elif model_type == "qwen3":
            temperature, top_p = 0.6, 0.95
        else:
            temperature, top_p = 1.0, 0.95
        self.generation_params = {
            "do_sample": True,
            "temperature": temperature,
            "top_p": top_p,
            "top_k": 20,
            "min_p": 0.0,
            "repetition_penalty": 1.0,
        }
        if not sample:
            self.generation_params = {"do_sample": False}
        if torch.backends.mps.is_available():
            device = "mps"
            dtype = torch.float16
        elif torch.cuda.is_available():
            device = "cuda"
            dtype = torch.float16
        else:
            device = "cpu"
            # Apple Silicon can run without Metal. Avoid doubling the weight footprint.
            apple_silicon = platform.system() == "Darwin" and platform.machine() == "arm64"
            dtype = torch.float16 if apple_silicon else torch.float32
        self.tokenizer = AutoTokenizer.from_pretrained(model_path, local_files_only=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            model_path, local_files_only=True, dtype=dtype,
        )
        self.model.to(device)
        self.model.eval()

    def generate_json(self, messages: list[dict]) -> dict:
        """Generate a response, remove thinking tokens, and parse a JSON object."""
        inputs = self.tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            enable_thinking=self.thinking,
            return_dict=True,
            return_tensors="pt",
        )
        input_length = inputs["input_ids"].shape[1]
        if input_length > MAX_INPUT_TOKENS:
            raise InferenceLimitError("Input exceeds the token budget")

        output_budget = 8192 if self.thinking else MAX_OUTPUT_TOKENS
        with torch.inference_mode():
            outputs = self.model.generate(
                **inputs.to(self.model.device),
                max_new_tokens=output_budget,
                **self.generation_params,
            )

        answer_tokens = outputs[0, input_length:].tolist()
        output_length = len(answer_tokens)
        record_usage(self.model_name, input_length, output_length)
        if self.thinking:
            end_thinking_id = self.tokenizer.convert_tokens_to_ids("</think>")
            if end_thinking_id not in answer_tokens:
                if output_length >= output_budget:
                    raise InferenceLimitError("Thinking did not finish within the output budget")
                raise ModelOutputError("Thinking response is missing </think>")
            answer_tokens = answer_tokens[answer_tokens.index(end_thinking_id) + 1:]

        answer = self.tokenizer.decode(answer_tokens, skip_special_tokens=True).strip()
        try:
            result = json.loads(answer)
        except json.JSONDecodeError as error:
            if output_length >= output_budget:
                raise InferenceLimitError("Final JSON did not finish within the output budget") from error
            raise ModelOutputError("Final answer must be valid JSON") from error

        if not isinstance(result, dict):
            raise ModelOutputError("Model response must be a JSON object")
        return result


class TicketHistoryRAG:
    """
    the rag part,including:
    1. prepare_history_documents: exclude evaluation IDs and randomly sample historical tickets.
    2. build_retriever: build or reuse a Chroma index for the supplied historical documents.
    """
    def prepare_history_documents(self, tickets, excluded_ids, count=2000, seed=42):
        from langchain_core.documents import Document
        history = []
        for ticket in tickets:
            if ticket['ticket_id'] not in excluded_ids and ticket['text'].strip(): #do not include blank and triage tickets
                history.append(ticket)

        sampled = random.Random(seed).sample(history, count)

        documents = []
        for ticket in sampled:
            metadata = {key: ticket[key] for key in ("ticket_id", "queue", "priority", "type", "language")}
            text = ticket['text']
            documents.append(Document(page_content=text, metadata=metadata))
        return documents

    def build_retriever(self, documents, embedding_model, top_k=3, cache_dir='.cache/triage_rag'):
        from chromadb.config import Settings
        from langchain_chroma import Chroma
        from langchain_huggingface import HuggingFaceEmbeddings
        from langchain_text_splitters import RecursiveCharacterTextSplitter

        if not documents:
            raise ValueError('Historical documents must not be empty')
        dtype = torch.float16 if torch.cuda.is_available() or torch.backends.mps.is_available() else torch.float32 #same as LocalLLM

        embeddings = HuggingFaceEmbeddings(
            model_name=embedding_model,
            model_kwargs={'local_files_only': True, 'model_kwargs': {'dtype': dtype}},
            encode_kwargs={'batch_size': 8, 'prompt': '', 'normalize_embeddings': True},
            query_encode_kwargs={'prompt_name': 'query', 'normalize_embeddings': True},
        )

        chunks = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100).split_documents(documents)
        signature = json.dumps({'model': os.path.realpath(embedding_model),
                                'encode': embeddings.encode_kwargs, 'query_encode': embeddings.query_encode_kwargs,
                                'chunks': [doc.model_dump() for doc in chunks]}, sort_keys=True)
        directory = os.path.join(cache_dir, hashlib.sha256(signature.encode()).hexdigest()[:16])
        settings = Settings(anonymized_telemetry=False)
        store = Chroma(collection_name='ticket_history', embedding_function=embeddings,
                       persist_directory=directory, client_settings=settings)
        if store._collection.count() != len(chunks):
            store.delete_collection()
            store = Chroma.from_documents(chunks, embeddings, collection_name='ticket_history',
                                          persist_directory=directory, client_settings=settings,
                                          ids=[str(i) for i in range(len(chunks))]) #vectorize creation
        print(f'History: {len(documents)} tickets; index: {directory}')
        return store.as_retriever(search_kwargs={'k': min(len(chunks), top_k * 8)})
