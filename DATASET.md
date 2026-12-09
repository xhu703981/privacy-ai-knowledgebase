# Enterprise Knowledge Base Dataset

## Dataset: Wix/WixQA

**License:** MIT  
**Source:** https://huggingface.co/datasets/Wix/WixQA  
**Paper:** https://arxiv.org/abs/2505.08643  
**Size:** 6,221 help center articles + Q&A pairs for evaluation

### Description

WixQA is an enterprise RAG (Retrieval-Augmented Generation) question-answering benchmark derived from the Wix Help Center. It contains real customer support documentation covering a wide range of enterprise topics:

- **Payment processing** - Wix Payments setup, refunds, verification
- **Domain management** - DNS settings, transfers, connections
- **Email configuration** - Google Workspace, forwarding, business email
- **Store operations** - Products, inventory, checkout, coupons
- **Booking services** - Staff schedules, service categories, automations
- **CMS and content** - Collections, sorting, backups
- **Account management** - Billing cycles, subscriptions, verification

The dataset includes **realistic sensitive-looking fields** (names, ticket IDs, locations, email addresses) that have been appropriately masked in the original source.

### Dataset Structure

The corpus consists of:

| Config | Description | Count |
|--------|-------------|-------|
| `wix_kb_corpus` | Full help center snapshot | 6,221 articles |
| `wixqa_expertwritten` | Expert-written Q&A pairs | 200 |
| `wixqa_simulated` | Distilled from chat logs | 200 |
| `wixqa_synthetic` | LLM-extracted Q&A | 6,221 |

Each article includes:
- **id**: Unique article identifier
- **url**: Public Wix Help Center URL
- **contents**: Full HTML-stripped article text
- **article_type**: `article`, `feature_request`, or `known_issue`

Q&A pairs include:
- **question**: End-user query
- **answer**: Markdown-formatted answer
- **article_ids**: Ground-truth article IDs for retrieval evaluation

### Why This Dataset?

**Chosen over alternatives:**

1. **nvidia/TechQA-RAG-Eval** (908 Q&A, Apache-2.0) - Good but smaller corpus
2. **tasksource/it-support-tickets** (2,229 tickets, CC BY 4.0) - Real tickets but no Q&A pairs
3. **benjaminmacklin/IT_Support_V2** (103k conversations) - Synthetic/generated
4. **onyx-dot-app/EnterpriseRAG-Bench** (500k+ docs, MIT) - Synthetic company data
5. **epiq-ai-labs/corporatebench** (232k docs, Apache-2.0) - Synthetic with temporal KB

**Wix/WixQA wins because:**
- ✅ Real enterprise content (not synthetic)
- ✅ MIT license (most permissive)
- ✅ Right size (6,221 articles - substantial but manageable)
- ✅ Has Q&A pairs for retrieval evaluation
- ✅ Looks like actual internal company docs
- ✅ Contains realistic PII-like fields for privacy layer testing
- ✅ Already structured for RAG workflows

### Download and Ingest

```bash
python scripts/download_wixqa.py
PYTHONPATH=kb-vault/src python scripts/ingest_wixqa.py
kb-vault/.venv/bin/python scripts/evaluate_wixqa.py --questions 200 --k 4
```

The raw corpus and the chunk JSON are excluded from git. The repository keeps `metadata.json`, a 10-article `sample_corpus.json`, and `eval_results.json`.

### Integration with kb-vault

The loader (`kb-vault/src/kb_vault/wixqa.py` and `scripts/load_wixqa.py`):

1. Reads each help-center article from the corpus
2. Uploads the original bytes with `POST /documents`. That call stores the encrypted file and returns.
3. The worker chunks the stored original with `parse_upload` (900-character target, 120-character overlap), then builds the BM25 index
4. `scripts/load_wixqa.py` polls `GET /documents/{id}/status` until the article is indexed or the parse has failed
5. Serves questions from `POST /retrieve`, which ranks with BM25 and, when the ONNX weights are present, fuses dense scores for chunks embedded by the current model

The local vault searches those chunks and sends the question plus the top passages to the Chutes API.

### Evaluation Results

Measured by `scripts/evaluate_wixqa.py` against the full corpus, using `kb_vault.retrieve.rank_chunks` with local embeddings off (BM25 only):

| Metric | Value | Setup |
|--------|-------|--------|
| Articles indexed | 6,221 | `wix_kb_corpus` |
| Chunks | 22,336 | vault text parser, 900-character target |
| Questions | 200 | `wixqa_expertwritten` |
| **Recall@4** | **0.300** (60/200) | gold article id is in the top 4 chunks |
| **MRR** | **0.205** | first gold article among distinct articles in those chunks; 0 if absent |

The raw result is `data/wixqa/eval_results.json`.

### License and Attribution

```
Dataset: Wix/WixQA
License: MIT
Citation: Cohen et al. (2025) - arXiv:2505.08643
Attribution: "Wix.com AI Research"
```

When using this dataset, cite the original paper and attribute Wix.com AI Research.
