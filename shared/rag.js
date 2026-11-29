/**
 * 浏览器本地检索。只在页面内存里切块、打分。
 * 命中的片段会放进加密载荷；未命中的段落不会离开浏览器，盲路由也看不到。
 */

function tokens(input) {
  const found = new Set();
  const source = String(input).toLowerCase();
  for (const word of source.match(/[a-z0-9_]{2,}/g) || []) found.add(word);
  const cjk = [...source].filter((char) => /[\u4e00-\u9fff]/.test(char));
  for (let i = 0; i < cjk.length - 1; i += 1) found.add(cjk[i] + cjk[i + 1]);
  return found;
}

/** 以空行分段。一段就是一个可检索片段。 */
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

/** 汉字二元组重叠率。topK 默认 1，避免把整份文件都塞进提示词。 */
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
