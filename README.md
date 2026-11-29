# 盲路由 Privacy AI Blind Router

员工在浏览器里提问。问题和私有文档片段先用飞地公钥做混合加密，盲路由只校验企业租户、只计费、只搬运密文。解密、推理、重新加密和零留存回执都发生在上游机密节点。这一版的上游是 `tee-enclave-mock`，用来把整条链路跑通，并留好换成 Phala RedPill 或 NEAR AI Cloud 的位置。

v1 全程 `stream: false`。整包加密，整包解密，没有流式。

## 架构

```text
浏览器工作台 :4317
  本地切块 / 检索
  Web Crypto：X25519 + HKDF-SHA256 + AES-256-GCM
        │  messages = Base64 密文
        ▼
盲路由 :8640
  校验企业 API Key，记请求次数和密文字节
  不持有私钥，不解密，原样转发
        ▼
tee-enclave-mock :8641
  用飞地私钥解密 → 本地存根或 OpenAI 兼容模型
  用浏览器临时公钥把回答封上
  Ed25519 签发零留存回执
        ▼
浏览器用钉扎信任根验回执，再用临时私钥解开回答
```

硬件证明不经过盲路由。工作台直接向飞地要证明，并用仓库里钉扎的公钥核验。核验不过，绿锁不亮，输入框保持禁用。

## 端口

| 服务 | 地址 | 作用 |
| --- | --- | --- |
| 工作台 | http://127.0.0.1:4317 | 员工聊天、本地知识库、绿锁、回执 |
| 盲路由 | http://127.0.0.1:8640 | `POST /v1/chat/completions`，`GET /health`，`GET /v1/usage` |
| 飞地 | http://127.0.0.1:8641 | `GET /v1/attestation`，`POST /v1/inference`，`GET /v1/adapter` |

健康检查：

```bash
curl -s http://127.0.0.1:8640/health
curl -s http://127.0.0.1:8641/health
```

盲路由的健康检查必须是 `"holdsPrivateKey": false`。飞地是 `true`，因为私钥只允许出现在那里。

## 环境

```bash
cp .env.example .env
```

不复制也能启动。未设置 `LLM_API_KEY` 时飞地使用带标签的本地存根，加密链路仍然完整。不要把真实密钥写进仓库，只放在 `.env`。

| 变量 | 作用 |
| --- | --- |
| `TEE_KEY_SEED` | 飞地密钥种子。默认 `privacy-ai-blind-router-demo-v1`。相同种子得到相同密钥，所以可以钉扎公钥。改种子后要运行 `node scripts/derive-trust.mjs` 并重新构建前端，否则绿锁失败关闭。 |
| `DEMO_API_KEY` | 演示企业的 API Key，默认 `sk-demo-blind-router`。这不是模型密钥。 |
| `TEE_PROVIDER` | `mock`（默认）、`openai-compatible`、`phala-redpill`、`near-ai`。 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | 仅当 `TEE_PROVIDER=openai-compatible` 且 `LLM_API_KEY` 非空时才会请求真实模型。可填 DeepSeek、Qwen、OpenRouter 等 OpenAI 兼容地址。 |
| `PHALA_*` / `NEAR_AI_*` | 两组都空着时，适配器返回明确的 `NOT_WIRED`，不会假装调用成功。两组都填上时才按 OpenAI 兼容形态出站。 |

密钥策略：飞地每次启动从种子派生 X25519 和 Ed25519，私钥不写磁盘。盲路由如果在环境里看到 `TEE_KEY_SEED`、`TEE_PRIVATE_KEY` 或任何模型 API Key，会拒绝启动。

## 启动

本地一键（Node 20+）：

```bash
./start.sh
```

后台运行：

```bash
./start.sh --detach
./scripts/stop.sh
```

`stop.sh` 只结束 `.run/instance.env` 里记录的进程，不按进程名清理。

Docker：

```bash
docker compose up --build
# 或
./start.sh --docker
```

三个服务都带健康检查。容器就绪后打开 http://127.0.0.1:4317 。不要同时跑本地进程和 Compose，端口会冲突。停止容器：

```bash
docker compose down
```

## 客户演示：证明路由看不到明文

准备：工作台已打开，左上角盾牌变成「机密通道已建立」。示例文件在 `samples/acme-travel-policy.txt`，里面有不会出现在其他段落的代号「青岚-7741」和审批人「林知夏」。食堂段落里的「番茄牛腩」不该被检索进去。

1. 点「机密通道已建立」。弹层里是硬件指纹、X25519 加密公钥、MRENCLAVE / MRSIGNER。这是 mock TDX 报告，`quote.body` 写着留给真实 DCAP 或 Phala quote 的位置。签名用的验签公钥钉在 `trust/pinned-public.json`，不从网络上临时信任。
2. 点「上传 TXT / PDF」，选 `samples/acme-travel-policy.txt`。切块只发生在这台浏览器里。也可以试 `samples/acme-note.pdf`，正文里有 `PDF-TOKEN-5521`。
3. 输入：`差旅报销的特殊代号和审批人分别是什么？` 然后点「发送」。
4. 打开 F12 → Network → 选中发往 `127.0.0.1:8640/v1/chat/completions` 的请求。Request Payload 里：
   - `stream` 是 `false`
   - `messages` 是一长串 Base64，不是消息数组
   - 用 Ctrl+F 搜「青岚」「林知夏」「差旅报销」，应该没有命中
5. 页面下方「发往盲路由的请求体」和 Network 里是同一份 JSON。回答区出现解密后的文字，并且带「零留存回执已验证」。未配置模型密钥时，回答以「【本地存根推理 · 未调用外部大模型】」开头，这是故意的标签。
6. 看路由日志。本地是 `.run/router.log`，容器是 `docker compose logs blind-router`。应有这一段，且 `head=` 后面仍是 Base64：

```text
======== 盲路由演示日志 / BLIND COURIER ========
[BLIND-ROUTER][CIPHERTEXT-ONLY] 我收到的 messages 是 Base64 密文。我没有私钥，不能也不打算解密。
[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant=demo-enterprise ... head=aVyQOl5WnnZgNsuN8+...
[BLIND-ROUTER][CIPHERTEXT-ONLY] 若上一行 head 能被读成中文问题或文档原文，则本演示失败。
```

飞地日志只有「解密成功」和字符数，不写问题，也不写文档。

## 绿锁和失败关闭

页面加载后先显示「正在核验硬件证明」。签名、测量值、硬件指纹、`reportData` 与钉扎信任根全部一致，盾牌才变绿，输入框才可编辑。

在弹层里：

- 「演练篡改证明」改掉加密公钥再验签。锁变红，文案是「失败关闭」，输入框禁用。
- 「演练错误信任根」用一把对不上的验签公钥。同样失败关闭。
- 「重新核验」重新向飞地取证明。通过后锁恢复为绿。

改了 `TEE_KEY_SEED` 却没重新钉扎时，表现和错误信任根一样：服务能起，聊天不能用。

## 回执

飞地对本次提问的摘要、回答的摘要、请求密文的摘要做 Ed25519 签名。浏览器用同一把钉扎验签公钥核验，并在本地重算两个摘要。对不上就扣下回答，不把未验证的内容当成飞地输出。回执声明 `zeroRetention: true`、`plaintextPersisted: false`、`stream: false`。

## 租户和用量

工作台预填 `sk-demo-blind-router`。盲路由把它换成租户「演示企业」，并在 `data/usage.json`（容器里是卷 `/data/usage.json`）记录请求次数和密文字节。错误的 Key 返回 401，不转发，不记 body。用量接口也不返回明文。

## 代码走读顺序

1. `shared/protocol.js`：浏览器和飞地共用的 X25519、HKDF、AES-GCM、证明和回执校验。
2. `frontend/src/App.tsx` 的 `send()`：本地检索，加密，发出前自检请求体不含明文。
3. `blind-router/src/index.js`：拒绝明文消息数组，打印密文演示日志，原样转发 `rawBody`。
4. `tee-enclave-mock/src/index.js`：解密、调用适配器、重新加密、签名回执。日志不写明文。
5. `tee-enclave-mock/src/adapters/inference.js`：`select` 在 `complete()`。`localStub` 是默认实现。`phalaRedpill()` 和 `nearAi()` 是替换点，缺配置时抛 `PHALA_REDPILL_NOT_WIRED` / `NEAR_AI_NOT_WIRED`。
6. `tee-enclave-mock/src/keys.js`：种子派生。真实 TEE 换硬件密封密钥时改 `loadKeys()`。
7. `shared/protocol.js` 的 `verifyAttestation()`：真实远程证明换掉 `quote.format === "mock-v1"` 这一处。

## 接上真实模型

`.env`：

```bash
TEE_PROVIDER=openai-compatible
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-你的密钥
LLM_MODEL=deepseek-chat
```

然后重启飞地。盲路由仍然不接触这把密钥，请求仍然是密文，仍然是 `stream: false`。

## 开发

```bash
node scripts/derive-trust.mjs   # 只刷新公钥钉扎，不写私钥
node scripts/prove.mjs          # 需先 ./start.sh --detach。校验密文、日志、绿锁、篡改、检索和回执
```

浏览器需要支持 Web Crypto 的 X25519（Chrome 133 及以上）。本仓库在 Chrome 157 上跑通过。
