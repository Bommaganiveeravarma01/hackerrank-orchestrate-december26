# Model usage and cost

This run generated 500 predictions. The portable lexical planner handled 500 and Apple handled 0. Planner fallbacks numbered 0.

| Local provider and model | Calls | Input tokens | Output tokens | Total tokens | Estimated API cost |
| --- | ---: | ---: | ---: | ---: | ---: |
| Xenova CLIP ViT-B/32, quantized ONNX text encoder | 464 | 10,611 | 0 | 10,611 | $0.00 |
| Xenova CLIP ViT-B/32, quantized ONNX image encoder | 773 | 0 | 0 | 0 | $0.00 |
| RapidOCR PP-OCRv4, local ONNX pipeline | 773 | 0 | 0 | 0 | $0.00 |
| Apple SystemLanguageModel.default, local planner | 0 | 0 | 0 | 0 | $0.00 |
| Overall | 2,010 | 10,611 | 0 | 10,611 | $0.00 |

**10,611 tokens in total**, averaging **21.22 per request**. Estimated external model charges were **$0.00 total** and **$0.00 per request**. All inference ran locally. This excludes hardware, electricity and setup costs.

Media processing opened 73 unique asset paths, reused 0 cached observations and encoded 773 new images or video frames.

CLIP text tokens are the lengths of actual tokenizer ID arrays passed to ONNX after truncation. Repeated queries reuse embeddings. Image encoders return vectors and OCR returns text from pixels. Neither has a language-token meter. Zero denotes no language tokens for these operations. One OCR invocation per image counts the full detection, direction and recognition pipeline once. The lexical planner has no model calls. All invoked text encoders and language-model calls have recorded token counts.

Only this scored inference run is included. Development runs, sample evaluation, tests, model downloads and optional model comparisons are excluded. Cache hits and planner choice affect usage.

Traces SHA-256 8a64eda6682b05ed5298ece87fe1782a28826b7c35d673b2a099276067c72523

Predictions SHA-256 04585545731ac4d34bc4b6ac71877bacfe883aa1434bb528d8955e2f687148ea
