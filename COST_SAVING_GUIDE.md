# Cost-Saving Guide: Reducing LLM API Costs

This guide explains how to significantly reduce or eliminate LLM API costs in the Customs Assistant through four strategies:

1. **Mock Provider** - Zero cost, for testing/CI
2. **Ollama (Local LLMs)** - Zero cost, requires local setup
3. **DeepSeek (API)** - Lower-cost text models for production-like flows
4. **Local ECJ Search** - 90% cheaper than web search

---

## Quick Reference

| Provider | Cost | Speed | Quality | Best For |
|----------|------|-------|---------|----------|
| **Mock** | $0 | Instant | Fixed patterns | Unit tests, CI/CD |
| **Ollama (llama3.2)** | $0 | Medium | Good | Development, offline use |
| **Ollama (phi4)** | $0 | Slow | Excellent | High-quality local use |
| **DeepSeek v4 Flash** | Low | Fast | Good | Text-heavy production flows |
| **OpenAI GPT-5-mini** | $0.005/call | Fast | Very Good | Production (default) |
| **Google Gemini + Search** | $0.02/call | Medium | Good | ECJ web search (expensive) |

---

## 1. Mock Provider (Zero Cost)

The Mock Provider returns pre-defined responses based on keyword patterns. It's ideal for:

- Unit testing without API costs
- CI/CD pipelines
- Rapid prototyping
- Load testing

### Usage

```bash
# Enable mock provider
export CUSTOMS_USE_MOCK_LLM=true

# Run your app or tests
python app/main.py
python -m pytest tests/
```

### Features

- Returns realistic TARIC codes for common products (laptops, meat, etc.)
- Simulates clarification questions for ambiguous items
- Tracks call counts and estimated cost savings
- No API keys required

### Example Output

```python
# Mock classification for "laptop computer"
{
    "taric_code": "8471300000",
    "description": "Portable automatic data-processing machines",
    "confidence": "high",
    "reasoning": "Heading 8471 covers automatic data-processing machines..."
}
```

### Extending Mock Responses

Edit `src/customs_assistant/core/mock_llm_provider.py` to add new patterns:

```python
CLASSIFICATION_RESPONSES = {
    r"your_pattern_here": {
        "taric_code": "1234567890",
        "description": "Your product",
        "confidence": "high",
        ...
    }
}
```

---

## 2. Ollama Local LLMs (Zero Cost)

Run open-source models locally using [Ollama](https://ollama.com). No API costs, works offline.

### Installation

```bash
# 1. Install Ollama
# macOS/Linux: curl -fsSL https://ollama.com/install.sh | sh
# Windows: Download from https://ollama.com

# 2. Pull a recommended model
ollama pull llama3.2        # 3B params, fast, good JSON
ollama pull qwen2.5         # 7B params, excellent JSON, multilingual
ollama pull phi4            # 14B params, highest quality

# 3. Verify it's running
curl http://localhost:11434/api/tags
```

### Configuration

```bash
# Set environment variables
export CUSTOMS_LLM_PROVIDER=ollama
export CUSTOMS_LLM_MODEL=llama3.2

# Or for specific tasks
export CUSTOMS_CLASSIFICATION_PROVIDER=ollama
export CUSTOMS_CLASSIFICATION_MODEL=qwen2.5
export CUSTOMS_ORIGIN_PROVIDER=ollama
export CUSTOMS_VALUATION_PROVIDER=ollama

# Run your app
python app/main.py
```

### Hardware Requirements

| Model | RAM Needed | GPU | Speed |
|-------|-----------|-----|-------|
| llama3.2 (3B) | 4GB | Optional | Fast |
| qwen2.5 (7B) | 8GB | Recommended | Medium |
| phi4 (14B) | 16GB | Strongly recommended | Slower |

### Cloud Ollama (Alternative)

If you don't have local GPU resources, use [Ollama Cloud](https://ollama.com/blog/ollama-cloud) or run Ollama on a GPU cloud instance:

```bash
# Example: Run Ollama on RunPod or similar
export OLLAMA_HOST=http://your-runpod-url:11434
export CUSTOMS_LLM_PROVIDER=ollama
```

---

## 3. DeepSeek API (Low-Cost Text Models)

DeepSeek is a good middle ground when you want lower API cost than premium
providers but still need reliable structured JSON for text workflows.

### Configuration

```bash
export DEEPSEEK_API_KEY=your_deepseek_api_key_here

export CUSTOMS_CLASSIFICATION_PROVIDER=deepseek
export CUSTOMS_CLASSIFICATION_MODEL=deepseek-v4-flash

export CUSTOMS_ORIGIN_PROVIDER=deepseek
export CUSTOMS_ORIGIN_MODEL=deepseek-v4-flash

export CUSTOMS_VALUATION_PROVIDER=deepseek
export CUSTOMS_VALUATION_MODEL=deepseek-v4-flash
```

### Notes

- Best fit for text-based classification, origin, valuation, and batch parsing.
- Not suitable for image-based workflows in this repository.
- OCR for scanned PDFs still depends on Mistral or local text extraction.

---

## 4. Local ECJ Search (90% Cheaper)

The ECJ (European Court of Justice) search can use:

- **Local embeddings** (cheap, fast, offline): `CUSTOMS_ECJ_MODE=local` ⭐ Recommended
- **LLM web search** (expensive, real-time): `CUSTOMS_ECJ_MODE=llm`

### Setup Local Search (One-time)

```bash
# Build the local embeddings index
python setup_ecj_index.py

# This creates: src/customs_assistant/data/ecj_index/
# - ~500MB of vector embeddings
# - Fast similarity search
# - No API calls needed at runtime
```

### Configuration

```bash
# Use local search (default, cheap)
export CUSTOMS_ECJ_MODE=local

# Only use LLM search for real-time queries (expensive)
export CUSTOMS_ECJ_MODE=llm
export CUSTOMS_ECJ_PROVIDER=google
export CUSTOMS_ECJ_MODEL=gemini-2.0-flash
```

### Cost Comparison

| Search Mode | Cost per Query | Annual (1000 queries) |
|-------------|---------------|----------------------|
| Local embeddings | $0 | $0 |
| Google Gemini + Search | ~$0.02 | $20 |

---

## 4. Mixed Strategy (Recommended for Production)

Use different providers for different tasks based on their cost/quality tradeoffs:

```bash
# High-volume tasks: Use cheapest option
export CUSTOMS_CLASSIFICATION_PROVIDER=ollama
export CUSTOMS_CLASSIFICATION_MODEL=llama3.2

# High-accuracy tasks: Use best model
export CUSTOMS_ORIGIN_PROVIDER=openai
export CUSTOMS_ORIGIN_MODEL=gpt-5-mini

# Valuation (complex): Use reliable model
export CUSTOMS_VALUATION_PROVIDER=openai
export CUSTOMS_VALUATION_MODEL=gpt-5-mini

# ECJ Search: Always use local
export CUSTOMS_ECJ_MODE=local
```

---

## 5. Testing Cost-Saving Options

Run the included test script:

```bash
# Test all cost-saving options
python test_cost_saving_options.py

# Test with mock provider
CUSTOMS_USE_MOCK_LLM=true python test_cost_saving_options.py

# Test with Ollama
CUSTOMS_LLM_PROVIDER=ollama CUSTOMS_LLM_MODEL=llama3.2 python test_cost_saving_options.py
```

---

## 6. Cost Estimates

### Batch Processing Example

For a typical invoice with 10 line items:

| Provider | Cost per Item | Cost per Invoice | Annual (100 invoices/mo) |
|----------|--------------|------------------|-------------------------|
| OpenAI GPT-5-mini | $0.015 | $0.15 | $180 |
| OpenAI GPT-4o | $0.03 | $0.30 | $360 |
| Ollama (local) | $0 | $0 | $0 |
| Mock | $0 | $0 | $0 |

**Savings with Ollama: $180/year per 100 invoices/month**

---

## 7. Troubleshooting

### Mock Provider Issues

```bash
# Verify mock is being used
python -c "
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.mock_llm_provider import MockLLMProvider
p = get_llm_provider()
print(f'Provider: {type(p).__name__}')
print(f'Is Mock: {isinstance(p, MockLLMProvider)}')
"
```

### Ollama Connection Issues

```bash
# Check if Ollama is running
curl http://localhost:11434/api/tags

# List available models
ollama list

# Check logs
ollama serve  # Run in foreground to see errors
```

### JSON Parsing with Ollama

If Ollama returns invalid JSON:

1. Use a model with better JSON support: `qwen2.5` or `llama3.2`
2. Increase temperature slightly: `CUSTOMS_LLM_TEMPERATURE=0.2`
3. Check Ollama version: `ollama --version` (should be 0.3.0+)

---

## 8. Migration Path

Starting a new project? Follow this progression:

1. **Development**: Use `CUSTOMS_USE_MOCK_LLM=true` (instant, free)
2. **Testing**: Use Ollama locally (realistic, free)
3. **Staging**: Use OpenAI GPT-5-mini (production-like, cheap)
4. **Production**: Use OpenAI GPT-5-mini with ECJ local search (reliable, optimized)

---

## Summary

| Goal | Solution | Cost |
|------|----------|------|
| Zero-cost testing | Mock provider | $0 |
| Zero-cost development | Ollama local | $0 |
| Cheaper ECJ search | LOCAL mode | $0 |
| Balanced production | OpenAI GPT-5-mini + local ECJ | ~$0.005/call |

**Recommended production setup**:
```bash
export CUSTOMS_CLASSIFICATION_PROVIDER=openai
export CUSTOMS_CLASSIFICATION_MODEL=gpt-5-mini
export CUSTOMS_ECJ_MODE=local  # Saves 90% on ECJ lookups
```

For questions, see `test_cost_saving_options.py` or run the demo.
