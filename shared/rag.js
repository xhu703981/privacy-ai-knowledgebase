/**
 * Browser-local retrieval. Chunking and scoring stay in page memory.
 * Matched passages go into the encrypted payload. Unmatched paragraphs never leave the browser, so the blind router cannot see them.
 */

function tokens(input) {
  const found = new Set();
  const source = String(input).toLowerCase();
  for (const word of source.match(/[a-z0-9_]{2,}/g) || []) found.add(word);
  const cjk = [...source].filter((char) => /[\u4e00-\u9fff]/.test(char));
  for (let i = 0; i < cjk.length - 1; i += 1) found.add(cjk[i] + cjk[i + 1]);
  return found;
}

/** Split on blank lines. One paragraph is one retrievable passage. */
export function chunkText(text, source) {
  return String(text)
    .replace(/\r\n/g, "\n")
    .split(/\n\s*\n/)
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part, index) => ({
      id: `${source}#${index + 1}`,
      source,
      text: part,
    }));
}

/** Overlap of English words and CJK bigrams. topK defaults to 1 so a whole file is not packed into the prompt. */
export function retrieve(query, chunks, topK = 1) {
  const queryTokens = tokens(query);
  if (queryTokens.size === 0) return [];
  return chunks
    .map((chunk) => {
      const chunkTokens = tokens(chunk.text);
      let hits = 0;
      for (const token of queryTokens) {
        if (chunkTokens.has(token)) hits += 1;
      }
      return { ...chunk, score: hits / queryTokens.size, hits };
    })
    .filter((chunk) => chunk.hits > 0)
    .sort((a, b) => b.score - a.score || b.hits - a.hits)
    .slice(0, topK);
}
