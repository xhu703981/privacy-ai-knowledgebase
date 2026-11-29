# 盲路由 Privacy AI Blind Router

员工在浏览器里提问。问题和私有文档片段先用飞地公钥做混合加密，盲路由只校验企业租户、只计费、只搬运密文，并在事后记下回执的单向摘要。解密、推理、重新加密和零留存回执都发生在上游机密节点。

这一版的上游是 `tee-enclave-mock`。它可以按开关调用 OpenAI 兼容模型、Phala RedPill 或 NEAR AI Cloud。没有密钥或调用失败时，自动回到演示存根，并且不会把回退说成真实调用。`TEE_PROVIDER=chutes` 是另一条通道：浏览器用 Chutes 的 ML-KEM 公钥加密，8641 只转发密文。证明不通过就熔断，不会改用演示飞地公钥。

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
  对零留存回执做 SHA-256，写入本地账本
  可选：把这 32 字节提交到 EVM
        ▼
tee-enclave-mock :8641
  用飞地私钥解密
  使用密文里已经带上的文档片段（不另建明文知识库）
  演示存根，或 OpenAI 兼容 / Phala / NEAR（失败则回退存根）
  用浏览器临时公钥把回答封上
  Ed25519 签发零留存回执
        ▼
浏览器用钉扎信任根验回执，再用临时私钥解开回答
核对抽屉对比回执摘要和锚定记录
```

硬件证明不经过盲路由。演示通道里，工作台直接向飞地要证明，并用仓库里钉扎的公钥核验。核验不过，右上角变为红标，输入框保持禁用。

Chutes 通道同样不经过盲路由取证明。浏览器生成 64 位十六进制随机数，8641 用它向 Chutes 取证据并跑 Intel DCAP 与 NVIDIA 证明，浏览器再自己核对 `report_data`。绿盾亮起之前，请求不会加密发出。`stream` 仍是 false。

## 端口

| 服务 | 地址 | 作用 |
| --- | --- | --- |
| 工作台 | http://127.0.0.1:4317 | 安全对话、场景卡片、知识库、安全徽章、核对抽屉 |
| 盲路由 | http://127.0.0.1:8640 | `POST /v1/chat/completions`，`GET /v1/anchors/:id`，`GET /health` |
| 飞地 | http://127.0.0.1:8641 | `GET /v1/channel`，`GET /v1/attestation`，`POST /v1/inference`；Chutes 时还有 `POST /v1/chutes/verify` 和 `POST /v1/chutes/invoke` |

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

不复制也能启动。默认是演示存根，加密链路仍然完整。不要把真实密钥写进仓库，只放在 `.env`。

### MOCK_MODE 和 TEE_PROVIDER

8641 上用一个开关切换演示和真实模型。除 `chutes` 外，`MOCK_MODE` 优先。

| MOCK_MODE | TEE_PROVIDER | 实际行为 |
| --- | --- | --- |
| `true` 或 `1` | 除 `chutes` 外 | 演示存根。填了模型密钥也不出站。 |
| 任意 | `chutes` | Chutes 通道。不回退演示飞地公钥。证明失败则熔断。 |
| `false` 或 `0` | `phala-redpill` | 调 Phala。缺密钥或失败则回退存根。 |
| `false` 或 `0` | `near-ai` | 调 NEAR。缺 `NEAR_AI_BASE_URL` 或密钥则回退存根。 |
| `false` 或 `0` | `mock`、空，或其他非 chutes | 按 OpenAI 兼容接口调用。缺 `LLM_API_KEY` 则回退存根。 |
| 不设置 | `mock` 或空 | 演示存根。这是没写 `.env` 时的行为。 |
| 不设置 | `openai-compatible` / `phala-redpill` / `near-ai` | 与旧版一样走对应适配器，失败则回退存根。 |

回退只出现在飞地日志（`calledUpstream` 为 false）和核对抽屉的「推理来源」。对话气泡里是业务回答，不写适配器名称。

真实模型示例：

```bash
MOCK_MODE=false
TEE_PROVIDER=openai-compatible
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-你的密钥
LLM_MODEL=deepseek-chat
```

然后只重启飞地。盲路由如果在环境里看到 `LLM_API_KEY`、`PHALA_API_KEY`、`NEAR_AI_API_KEY`、`CHUTES_API_KEY`、`CHUTES_KEY_DIR`、`TEE_KEY_SEED`、`TEE_PRIVATE_KEY`，或任何值里含有 `cpk_`，会拒绝启动。`./start.sh` 启动路由时会去掉这些变量。

### Chutes 机密计算

默认的 `./start.sh` 和 `docker compose` 不需要 Chutes 密钥，仍走演示飞地。要改用真实 TEE：

```bash
TEE_PROVIDER=chutes
CHUTES_MODEL=Qwen/Qwen3.8-27B-TEE
# 可选。只和目录里的 chute_id 核对，对不上就停止。不要写实例 ID。
CHUTES_CHUTE_ID=
# 二选一，只放在 8641 上。不要提交，也不要给 8640。
CHUTES_KEY_DIR=/home/xhu70/chutes-key
# CHUTES_API_KEY=cpk_...
```

钥匙文件是该目录下的 `api-key`。2026-11-29 的目录里，`Qwen/Qwen3.8-27B-TEE` 的 `confidential_compute` 为 true，chute id 为 `9ecb73cc-909b-5334-9cd8-74985945cff5`。实例是临时的，有的会出现在 `failed_instance_ids` 里，那些不会被拿来加密。

8641 所在的机器还要能跑：

```bash
pip install dcap-qvl nv-attestation-sdk cryptography
```

工作台会自己生成证明随机数。8641 用这枚随机数取证据，跑 Intel TDX DCAP 和 NVIDIA GPU 证明，并核对 RSA 持有签名。浏览器再用 quote 字节重算 `SHA256(随机数字符串 + E2E 公钥的 Base64 字符串)`，和 `report_data` 的前 32 字节比较。全部通过之后，右上角才是「硬件级端到端加密已开启」，问题用 ML-KEM-768、HKDF-SHA256、gzip 和 ChaCha20-Poly1305 加密，并带上 `e2e_response_pk`。回答在浏览器里解开。

8640 只转发已经加密的报文，日志只有密文。8641 在这条通道上不解密问题。没有密钥、目录不是机密计算、DCAP 不是 `UpToDate`、debug 没确认关闭、GPU 证明没跑、签名缺失，或没有实例通过，都会熔断。这时不会改用演示公钥，抽屉也不会把 mock-v1 写成 Chutes 的结果。证据能解析，不等于 DCAP 已通过。

### Phala RedPill 和 NEAR AI Cloud

```bash
MOCK_MODE=false
TEE_PROVIDER=phala-redpill
PHALA_API_KEY=你的密钥
# 可选。留空时默认 https://api.redpill.ai/v1
# 也可以写成 https://inference.phala.com/v1
PHALA_BASE_URL=
PHALA_MODEL=
# 可选。留空时请求 {基址}/aci/attestation?nonce=64位十六进制
PHALA_ATTESTATION_URL=
```

```bash
MOCK_MODE=false
TEE_PROVIDER=near-ai
NEAR_AI_BASE_URL=https://你的-near-主机/v1
NEAR_AI_API_KEY=你的密钥
NEAR_AI_MODEL=
# 只有填写了这一项才会去取 NEAR 的远程证明
NEAR_ATTESTATION_URL=
```

也可以不改 `TEE_PROVIDER`，单独设置 `ATTESTATION_URL` 和 `ATTESTATION_API_KEY` 去取一份远程证明。`MOCK_MODE=true` 时不会发这个请求。

远程证明取回后，放在签名报告的 `remoteAttestation` 里，状态是 `fetched`。没配置是 `not-configured`，请求失败是 `fallback`。加密公钥、`quote.format=mock-v1` 和浏览器钉扎的信任根保持不变，所以绿标不会因为供应商接口抖动而熄灭。核对抽屉会写明：加密通道仍使用演示飞地密钥，没有把远程报告当成验签根。

没有密钥、地址错误或超时时，推理回退到演示存根，对话仍然能完成。日志和抽屉不会写成“已调用 Phala / NEAR”。

### 链上锚定

每一张零留存回执出来之后，盲路由对回执做 SHA-256，写入 `data/anchor-ledger.json`（容器里是 `/data/anchor-ledger.json`）。账本里没有问题、没有文档、也没有密文，只有回执摘要、模拟或真实的交易哈希、模式和时间。

默认不需要链。交易哈希是 `0x` 加上 64 位十六进制，由摘要确定性算出，抽屉里标明「本地模拟锚定，未广播上链」。核对时会重算：摘要被改过，或模拟哈希对不上，状态变为「校验不一致」。

要真正提交到 EVM（例如 Base Sepolia）：

```bash
CHAIN_RPC_URL=https://sepolia.base.org
CHAIN_PRIVATE_KEY=0x你的测试网私钥
CHAIN_NAME=base-sepolia
```

链上 `data` 只有那 32 字节摘要。账户需要有 gas。提交失败会改用模拟哈希，模式记为 `simulated-fallback`，不会假装已经上链。这把私钥不是飞地解密密钥，只放在盲路由进程里，不要写入仓库。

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

打开 [安全对话](http://127.0.0.1:4317)。

Docker：

```bash
docker compose up --build
# 或
./start.sh --docker
```

三个服务都带健康检查。不要同时跑本地进程和 Compose，端口会冲突。停止容器：

```bash
docker compose down
```

## 给客户看的演示

准备：工作台已打开。右上角是一枚胶囊：`🛡️ 硬件级端到端加密已开启（零留存）`。左侧只有「+ 新建安全对话」、历史对话和「企业知识库文档上传」。右侧是场景卡片：合同风险排查、财务制度问答、标书初稿生成。

示例文件在 `samples/acme-travel-policy.txt`。第二章有代号「青岚-7741」和审批人「林知夏」。食堂段落里的「番茄牛腩」不该被检索进去。

1. 点左侧「企业知识库文档上传」，选择 `samples/acme-travel-policy.txt`。切块只发生在这台浏览器里。也可以试 `samples/acme-note.pdf`，正文里有 `PDF-TOKEN-5521`。
2. 点「财务制度问答」，或自己输入：`差旅报销的特殊代号和审批人分别是什么？`
3. 对话里只有提问气泡、回答气泡，以及回答下方很小的 `[已通过防窃听验签]`。没有请求体、没有公钥、没有端口。
4. 打开 F12 → Network → 选中发往 `127.0.0.1:8640/v1/chat/completions` 的请求。这是给技术同事的旁证，台上不必打开：
   - `stream` 是 `false`
   - `messages` 是一长串 Base64，不是消息数组
   - 用 Ctrl+F 搜「青岚」「林知夏」「差旅报销」，应该没有命中
5. 点右上角胶囊，或点回答下的 `[已通过防窃听验签]`。核对抽屉里是三件事：加密前的文字和离开电脑的密文、硬件指纹、锚定交易哈希和「校验通过」。默认会写明这是本地模拟锚定，没有广播上链。推理来源写「演示存根，未调用外部模型」。
6. 看路由日志。本地是 `.run/router.log`，容器是 `docker compose logs blind-router`。应有密文行，且 `head=` 后面仍是 Base64，全文搜不到「青岚」：

```text
======== 盲路由演示日志 / BLIND COURIER ========
[BLIND-ROUTER][CIPHERTEXT-ONLY] 我收到的 messages 是 Base64 密文。我没有私钥，不能也不打算解密。
[BLIND-ROUTER][CIPHERTEXT-ONLY] tenant=demo-enterprise ... head=...
[BLIND-ROUTER][CIPHERTEXT-ONLY] 若上一行 head 能被读成中文问题或文档原文，则本演示失败。
[BLIND-ROUTER][ANCHOR] receipt=... sha256=... mode=simulated tx=0x...
```

飞地日志只有「解密成功」和字符数，不写问题，也不写文档。

若证明与内置信任根不一致，胶囊变为 `⚠️ 安全环境异常·已熔断`，输入框和场景卡片都不可用。改了 `TEE_KEY_SEED` 却没重新钉扎时就是这个结果。服务还在，聊天不能用。

## 回执和锚定

飞地对本次提问的摘要、回答的摘要、请求密文的摘要做 Ed25519 签名。浏览器用钉扎的验签公钥核验，并在本地重算两个摘要。对不上就扣下回答，页面只显示「这条回答没有通过验签，已不展示。」

回执声明 `zeroRetention: true`、`plaintextPersisted: false`、`stream: false`。这些字段在签名里，不铺在对话气泡上。锚定比对的是整张回执的 SHA-256。本地摘要和账本对不上时，抽屉状态是「校验不一致」。

## 租户

工作台不再展示企业 API Key，仍用 `public/config.json` 里的 `sk-demo-blind-router` 调用盲路由。路由把它换成租户「演示企业」，并记录请求次数和密文字节。错误的 Key 返回 401，不转发，不记 body。

```bash
curl -s -H "Authorization: Bearer sk-demo-blind-router" http://127.0.0.1:8640/v1/usage
curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer not-a-real-key" http://127.0.0.1:8640/v1/usage
```

## 代码走读顺序

1. `shared/protocol.js`：浏览器和飞地共用的 X25519、HKDF、AES-GCM、证明、回执，以及回执摘要和模拟交易哈希。
2. `frontend/src/App.tsx` 的 `sendQuestion()`：本地检索，加密，发出前自检请求体不含明文，验回执，再向路由核对锚定。
3. `blind-router/src/index.js`：拒绝明文消息数组，打印密文演示日志，原样转发 `rawBody`。响应体原样返回，只在响应头附上锚定结果。
4. `blind-router/src/anchor.js`：只哈希回执。可选的 EVM 提交失败就回退模拟。
5. `tee-enclave-mock/src/index.js`：解密、调用适配器、重新加密、签名回执。日志不写明文。
6. `tee-enclave-mock/src/mode.js`：`MOCK_MODE` 与 `TEE_PROVIDER` 的对应关系。`chutes` 不回退演示公钥。
7. `shared/chutes-bind.js` 与 `frontend/src/chutes/verify.ts`：先核对再加密。`shared/chutes-e2ee.js` 是浏览器里的 ML-KEM 报文。8640 不引用它。
8. `tee-enclave-mock/src/adapters/inference.js`：真实调用和回退。文档片段只来自已经解密的 messages。
9. `tee-enclave-mock/src/remote-attestation.js`：远程证明。失败写入 `fallback`，不替换加密公钥。
10. `tee-enclave-mock/src/keys.js`：种子派生。真实 TEE 换硬件密封密钥时改 `loadKeys()`。
11. `tee-enclave-mock/src/chutes/`：目录、证据、DCAP / GPU / RSA，以及密文转发。不解密用户问题。

## 已知边界

- 演示通道的绿标核验的是演示飞地的 Ed25519 证明和钉扎公钥。取回的 Phala 或 NEAR 报告不会替换这把加密公钥，也不会被当成已通过 DCAP / TDX 验签。抽屉会把这件事写清楚。
- `TEE_PROVIDER=chutes` 时，绿标只表示 Intel DCAP 状态为 UpToDate、TD debug 已关闭、浏览器核对过 `report_data`、NVIDIA GPU 证明已通过、并且 RSA 持有签名已通过。缺任何一项都熔断。没有 Chutes 密钥时不会假装已经完成加密推理。
- 默认交易哈希是本地模拟，不是链上交易。只有配了 `CHAIN_RPC_URL` 和 `CHAIN_PRIVATE_KEY` 并且提交成功，才标成已上链。
- 没有服务端明文知识库。检索发生在浏览器里，未命中的段落不会进入密文。
- 真实模型密钥和链上私钥都不进仓库。盲路由拒绝携带模型密钥启动。

## 开发

```bash
node scripts/derive-trust.mjs   # 只刷新公钥钉扎，不写私钥
node scripts/prove.mjs          # 需先 ./start.sh --detach。校验密文、日志、徽章、检索、回执和锚定
```

浏览器需要支持 Web Crypto 的 X25519（Chrome 133 及以上）。

复核工作台的步骤在 `.cursor/skills/verify-privacy-blind-router/`。
