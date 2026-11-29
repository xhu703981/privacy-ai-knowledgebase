/**
 * 浏览器与 tee-enclave-mock 共用的密码协议。
 *
 * 只使用 Web Crypto（globalThis.crypto.subtle），这样：
 *   - 员工浏览器里走的是 Web Crypto API，不引入第三方加密库；
 *   - 飞地 mock 用同一份代码解密，避免两侧“各自实现一遍”造成的字节差异。
 *
 * v1 约定（客户工程走读时按这个顺序讲）：
 *   1. 飞地长期持有一对 X25519 密钥。公钥放进远程证明，私钥只留在飞地进程里。
 *   2. 浏览器每次提问生成一对临时 X25519（ephemeral）。私钥不出页面内存。
 *   3. 双方做 X25519 ECDH，得到 32 字节共享秘密。
 *   4. HKDF-SHA256 派生 AES-256-GCM 密钥。请求与响应使用不同的 info，
 *      因此同一共享秘密会得到两把不同的对称密钥。
 *   5. AES-GCM 的附加认证数据（AAD）绑定本次临时公钥。密文被搬到别的密钥上会验证失败。
 *   6. 整包加密、整包解密。没有流式。stream 固定为 false。
 *   7. 飞地用同一把 Ed25519 签名密钥签发硬件证明和零留存回执。
 *      浏览器只用构建期钉扎的验签公钥，不信任响应里自带的公钥。
 */

const subtle = globalThis.crypto.subtle;
const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder();

export const REQUEST_INFO = "pabr-request-v1";
export const RESPONSE_INFO = "pabr-response-v1";
export const HKDF_SALT = "pabr-v1";

/** 递归按键名排序，保证签名字节与语言无关。不要改成普通 JSON.stringify。 */
export function canonicalJson(value) {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  const keys = Object.keys(value)
    .filter((key) => value[key] !== undefined)
    .sort();
  return `{${keys
    .map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`)
    .join(",")}}`;
}

export function bytesToB64(bytes) {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  let binary = "";
  for (let i = 0; i < arr.length; i += 1) binary += String.fromCharCode(arr[i]);
  return btoa(binary);
}

export function b64ToBytes(b64) {
  const binary = atob(b64);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

export async function sha256Hex(data) {
  const bytes = data instanceof Uint8Array ? data : textEncoder.encode(String(data));
  const digest = await subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

export function payloadBytes(payload) {
  return textEncoder.encode(canonicalJson(payload));
}

async function importX25519Public(raw) {
  return subtle.importKey("raw", raw, { name: "X25519" }, false, []);
}

export async function importX25519PrivatePkcs8(pkcs8) {
  return subtle.importKey("pkcs8", pkcs8, { name: "X25519" }, false, ["deriveBits"]);
}

export async function importEd25519PrivatePkcs8(pkcs8) {
  return subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, false, ["sign"]);
}

export async function importEd25519Public(rawOrB64) {
  const raw = typeof rawOrB64 === "string" ? b64ToBytes(rawOrB64) : rawOrB64;
  if (raw.length !== 32) {
    throw new Error(`Ed25519 公钥长度应为 32 字节，实际 ${raw.length}`);
  }
  return subtle.importKey("raw", raw, { name: "Ed25519" }, false, ["verify"]);
}

/** 浏览器每次发送前调用。返回的 privateKey 只留在内存，随这次请求结束即可丢弃。 */
export async function generateEphemeral() {
  const keyPair = await subtle.generateKey({ name: "X25519" }, true, ["deriveBits"]);
  const publicRaw = new Uint8Array(await subtle.exportKey("raw", keyPair.publicKey));
  return {
    privateKey: keyPair.privateKey,
    publicRaw,
    publicB64: bytesToB64(publicRaw),
  };
}

async function deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel) {
  const theirPublic = await importX25519Public(theirPublicRaw);
  // X25519：本端私钥 × 对端公钥 = 共享秘密。飞地与浏览器算出来的 32 字节必须相同。
  const shared = await subtle.deriveBits(
    { name: "X25519", public: theirPublic },
    myPrivateKey,
    256,
  );
  const hkdfKey = await subtle.importKey("raw", shared, "HKDF", false, ["deriveBits"]);
  const aesRaw = await subtle.deriveBits(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: textEncoder.encode(HKDF_SALT),
      info: textEncoder.encode(infoLabel),
    },
    hkdfKey,
    256,
  );
  return subtle.importKey("raw", aesRaw, { name: "AES-GCM" }, false, ["encrypt", "decrypt"]);
}

/**
 * 混合加密一个 JSON 对象。
 * myPrivateKey：浏览器临时私钥，或飞地长期私钥。
 * theirPublicRaw：对端 X25519 公钥原始 32 字节。
 * aadBytes：必须是本次浏览器临时公钥。请求和响应使用同一份 AAD。
 */
export async function seal({ myPrivateKey, theirPublicRaw, payload, aadBytes, infoLabel }) {
  const aesKey = await deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel);
  const iv = globalThis.crypto.getRandomValues(new Uint8Array(12));
  const ciphertext = new Uint8Array(
    await subtle.encrypt(
      { name: "AES-GCM", iv, additionalData: aadBytes },
      aesKey,
      payloadBytes(payload),
    ),
  );
  return {
    nonce: bytesToB64(iv),
    ciphertext: bytesToB64(ciphertext),
  };
}

/** 解密并 JSON.parse。认证失败（密钥错、AAD 错、密文被改）会抛错，调用方应失败关闭。 */
export async function openSeal({ myPrivateKey, theirPublicRaw, nonceB64, ciphertextB64, aadBytes, infoLabel }) {
  const aesKey = await deriveAesKey(myPrivateKey, theirPublicRaw, infoLabel);
  const iv = b64ToBytes(nonceB64);
  const ciphertext = b64ToBytes(ciphertextB64);
  const plain = await subtle.decrypt(
    { name: "AES-GCM", iv, additionalData: aadBytes },
    aesKey,
    ciphertext,
  );
  return JSON.parse(textDecoder.decode(plain));
}

export async function signBytes(privateKey, bytes) {
  const signature = await subtle.sign({ name: "Ed25519" }, privateKey, bytes);
  return new Uint8Array(signature);
}

export async function verifyBytes(publicKey, bytes, signature) {
  return subtle.verify({ name: "Ed25519" }, publicKey, signature, bytes);
}

/**
 * 核验飞地证明。失败时调用方必须保持聊天关闭。
 *
 * 替换真实 TEE 时，保留“签名 / 测量值 / reportData 绑定公钥”这三步的位置，
 * 把 quote.format === "mock-v1" 换成 DCAP 或 Phala 的 quote 校验。
 * 验签公钥来自调用方传入的 pin，不从报告里取。
 */
export async function verifyAttestation(report, pin) {
  if (!report || typeof report !== "object" || typeof report.signature !== "string") {
    return { ok: false, reason: "证明缺少签名" };
  }
  const { signature, ...body } = report;
  if (body.version !== "1.0" || body.type !== "mock-tee-attestation") {
    return { ok: false, reason: "证明类型不是本演示认识的 mock-tee-attestation" };
  }
  if (body.quote?.format !== "mock-v1") {
    return { ok: false, reason: "quote 格式无法识别。真实 TEE 需在 verifyAttestation 中替换校验器" };
  }
  let signatureOk = false;
  try {
    const publicKey = await importEd25519Public(pin.verifyingKey);
    signatureOk = await verifyBytes(
      publicKey,
      textEncoder.encode(canonicalJson(body)),
      b64ToBytes(signature),
    );
  } catch {
    signatureOk = false;
  }
  if (!signatureOk) {
    return { ok: false, reason: "证明签名与内置信任根不一致（报告被篡改，或飞地种子与钉扎公钥不是一对）" };
  }
  if (body.verifyingKey !== pin.verifyingKey) {
    return { ok: false, reason: "报告中的验签公钥与钉扎信任根不一致" };
  }
  if (body.mrEnclave !== pin.mrEnclave) {
    return { ok: false, reason: "MRENCLAVE 与钉扎测量值不一致" };
  }
  if (body.mrSigner !== pin.mrSigner) {
    return { ok: false, reason: "MRSIGNER 与钉扎签名者不一致" };
  }
  if (body.hardwareFingerprint !== pin.hardwareFingerprint) {
    return { ok: false, reason: "硬件指纹与钉扎值不一致" };
  }
  if (body.encryptionAlgorithm !== "X25519-HKDF-SHA256-AES-256-GCM") {
    return { ok: false, reason: "加密算法标识异常" };
  }
  const expectedReportData = await sha256Hex(`${body.encryptionPublicKey}|${body.mrEnclave}`);
  if (body.reportData !== expectedReportData) {
    return { ok: false, reason: "reportData 没有绑定加密公钥与测量值" };
  }
  if (body.encryptionPublicKey !== pin.encryptionPublicKey) {
    return { ok: false, reason: "加密公钥与钉扎公钥不一致" };
  }
  const expiresAt = Date.parse(body.expiresAt);
  const issuedAt = Date.parse(body.issuedAt);
  if (Number.isNaN(expiresAt) || expiresAt < Date.now()) {
    return { ok: false, reason: "证明已过期" };
  }
  if (Number.isNaN(issuedAt) || issuedAt > Date.now() + 5 * 60 * 1000) {
    return { ok: false, reason: "证明签发时间异常" };
  }
  return {
    ok: true,
    publicKey: body.encryptionPublicKey,
    hardwareFingerprint: body.hardwareFingerprint,
  };
}

/**
 * 核验零留存回执。promptSha256 / completionSha256 由调用方用本地明文重新计算后传入。
 * 对不上就说明回执不是对“这一次问题”签发的。
 */
export async function verifyReceipt(receipt, pin, expected) {
  if (!receipt || typeof receipt !== "object" || !receipt.body || typeof receipt.signature !== "string") {
    return { ok: false, reason: "回执结构不完整" };
  }
  const { body, signature } = receipt;
  let signatureOk = false;
  try {
    const publicKey = await importEd25519Public(pin.verifyingKey);
    signatureOk = await verifyBytes(
      publicKey,
      textEncoder.encode(canonicalJson(body)),
      b64ToBytes(signature),
    );
  } catch {
    signatureOk = false;
  }
  if (!signatureOk) {
    return { ok: false, reason: "回执签名无效" };
  }
  if (body.type !== "zero-retention-inference-receipt" || body.v !== 1) {
    return { ok: false, reason: "回执类型不正确" };
  }
  if (body.zeroRetention !== true || body.plaintextPersisted !== false) {
    return { ok: false, reason: "回执没有声明零留存" };
  }
  if (body.stream !== false) {
    return { ok: false, reason: "回执不是 stream:false" };
  }
  if (expected?.promptSha256 && body.promptSha256 !== expected.promptSha256) {
    return { ok: false, reason: "回执中的提问摘要与浏览器本地明文不一致" };
  }
  if (expected?.completionSha256 && body.completionSha256 !== expected.completionSha256) {
    return { ok: false, reason: "回执中的回答摘要与解密结果不一致" };
  }
  return { ok: true, body };
}

/** 回执的单向摘要。账本和链上只放这 32 字节，不放业务明文，也不放密文。 */
export async function receiptDigest(receipt) {
  return sha256Hex(canonicalJson({ body: receipt.body, signature: receipt.signature }));
}

/**
 * 离线演示用的模拟交易哈希。
 * 同一回执摘要永远算出同一个 0x 值，所以能发现账本被改过。它不是一笔真实上链交易。
 */
export async function simulatedTxHash(receiptSha256) {
  const digest = await sha256Hex(`pabr-sim-anchor-v1:${receiptSha256}`);
  return `0x${digest}`;
}

/**
 * 浏览器用本地回执重算摘要，再和锚定记录对比。
 * 模拟锚定还要能从摘要重新算出交易哈希；对不上就是被改过。
 */
export async function compareAnchor(receipt, record) {
  if (!record || typeof record.receiptSha256 !== "string" || typeof record.txHash !== "string") {
    return "missing";
  }
  const local = await receiptDigest(receipt);
  if (local !== record.receiptSha256) return "mismatch";
  if (record.mode === "evm") return "verified";
  const expected = await simulatedTxHash(local);
  return record.txHash === expected ? "verified" : "mismatch";
}
