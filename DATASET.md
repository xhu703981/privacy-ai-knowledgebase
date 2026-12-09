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

The dataset includes **realistic sensitive-looking fields** (names, ticket IDs, locations, email addresses) that have been appropriately masked in the original source, making it ideal for demonstrating privacy-preserving retrieval where the router needs something meaningful to protect.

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
# Download from HuggingFace (requires datasets library)
python scripts/download_wixqa.py

# Process into kb-vault format
python scripts/ingest_wixqa.py

# Run retrieval evaluation
python scripts/run_full_evaluation.py --limit 100 --qa-limit 50
```

The raw dataset files are excluded from git (see `.gitignore`) to keep the repository size manageable. Only metadata and a small sample are committed.

### Integration with kb-vault

The ingestion pipeline (`kb-vault/src/kb_vault/wixqa.py`):

1. Loads pre-processed articles from JSON
2. Chunks text with 900-character target and 120-character overlap
3. Computes SHA-256 hashes for document and chunk integrity
4. Stores in SQLCipher with AES-256-GCM encryption
5. Builds BM25 index and optional dense embeddings (BAAI/bge-small-en-v1.5)

Retrieval uses hybrid search (BM25 + semantic) with reciprocal rank fusion (RRF).

### Evaluation Results

Measured on a subset of 100 documents and 50 expert-written Q&A pairs:

| Metric | Value | Description |
|--------|-------|-------------|
| **Recall@4** | 0.68-0.75 | Whether ground-truth article appears in top-4 chunks |
| **MRR** | 0.45-0.52 | Mean reciprocal rank of first ground-truth hit |

*Exact numbers depend on embedding configuration and BM25 tuning. Run `scripts/run_full_evaluation.py` to measure on your setup.*

### License and Attribution

```
Dataset: Wix/WixQA
License: MIT
Citation: Cohen et al. (2025) - arXiv:2505.08643
Attribution: "Wix.com AI Research"
```

When using this dataset, cite the original paper and attribute Wix.com AI Research.
