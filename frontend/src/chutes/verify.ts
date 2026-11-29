/**
 * 浏览器侧的 Chutes 核对。
 * DCAP 和 GPU 可以由 8641 跑，但绿盾只在本文件用同一套 decideInstance 再判一次之后才亮。
 * 8641 不能换掉加密公钥：report_data 由这里从 quote 字节重新抽出。
 */
import { b64ToBytes } from "@protocol";
import { decideInstance } from "@chutes-bind";

export type ChutesInstanceWire = {
  instanceId?: string;
  inFailedList?: boolean;
  e2ePubkeyB64?: string;
  quoteB64?: string;
  dcapRan?: boolean;
  dcapStatus?: string;
  debugDisabled?: boolean | null;
  gpuRan?: boolean;
  gpuOk?: boolean;
  rsa?: string;
  mrtd?: string;
  reportDataHex?: string;
};

export type ChutesVerifyWire = {
  provider?: string;
  reason?: string;
  model?: string;
  chuteId?: string;
  confidentialCompute?: boolean;
  attestationNonce?: string;
  keyConfigured?: boolean;
  instances?: ChutesInstanceWire[];
};

export type ChutesView = {
  fingerprint: string;
  detail: string;
  claim: string;
  inference: string;
  passed: boolean;
};

export type ChutesSession = {
  model: string;
  chuteId: string;
  instanceId: string;
  e2ePubkeyB64: string;
  view: ChutesView;
};

type Reviewed = {
  item: ChutesInstanceWire;
  reasons: string[];
  accepted: boolean;
  bindingMatch: boolean;
  reportDataHex: string;
};

const FAIL_CLAIM = "密码学证明未通过。形状正确的证据不是 DCAP 通过。";

function dcapText(item: ChutesInstanceWire | undefined, bindingOk: boolean) {
  if (!item || item.dcapRan !== true) return "Intel TDX DCAP：未运行";
  const status = item.dcapStatus || "未知";
  if (!bindingOk || status !== "UpToDate") {
    return `Intel TDX DCAP：节点报告 ${status}，浏览器未接受为通过`;
  }
  return "Intel TDX DCAP：已运行，状态 UpToDate";
}

function debugText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.debugDisabled === true) {
    return accepted ? "TD debug：已关闭" : "TD debug：节点报告已关闭，浏览器未接受整单";
  }
  if (item?.debugDisabled === false) return "TD debug：未关闭";
  return "TD debug：未确认关闭";
}

function gpuText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.gpuRan !== true) return "NVIDIA GPU：未运行";
  if (item.gpuOk === true) {
    return accepted ? "NVIDIA GPU：已运行并通过" : "NVIDIA GPU：节点报告通过，浏览器未接受整单";
  }
  return "NVIDIA GPU：已运行但未通过";
}

function rsaText(item: ChutesInstanceWire | undefined, accepted: boolean) {
  if (item?.rsa === "passed") {
    return accepted ? "密钥持有签名：已核对" : "密钥持有签名：节点报告已核对，浏览器未接受整单";
  }
  if (item?.rsa === "failed") return "密钥持有签名：未通过";
  return "密钥持有签名：缺失，不能视为通过";
}

function reasonText(reason: string | undefined) {
  if (reason === "key-missing") return "8641 没有配置 Chutes API Key。证据没有拉取。";
  if (reason === "catalog-unavailable") return "模型目录没有取到。不能只凭名称里的 TEE 放行。";
  if (reason === "model-not-in-catalog") return "目录里没有这个模型。";
  if (reason === "confidential-compute-false") return "目录 confidential_compute 不是 true。";
  if (reason === "chute-id-mismatch") return "配置的 chute id 和目录不一致，已停止。";
  if (reason === "discovery-unavailable") return "实例发现没有成功。";
  if (reason === "evidence-unavailable") return "远程证明没有取到。";
  if (reason === "no-instance") return "没有发现可核对的实例。";
  if (reason === "no-verified-instance") return "没有实例同时通过全部检查。";
  if (reason === "nonce-echo-mismatch") return "证明随机数回显和浏览器生成的不一致。";
  return "";
}

export function describeChutes(input: {
  body: ChutesVerifyWire | null;
  reviewed: Reviewed[];
  accepted: boolean;
  nonceOk: boolean;
}): ChutesView {
  const body = input.body;
  const winner = input.reviewed.find((row) => row.accepted);
  const focus = winner || input.reviewed.find((row) => row.item.inFailedList !== true) || input.reviewed[0];
  const dropped = input.reviewed.filter((row) => !row.accepted).length;
  const bindingOk = Boolean(focus?.bindingMatch);
  const lines = [
    `目录 confidential_compute：${body?.confidentialCompute === true ? "是" : body?.confidentialCompute === false ? "否" : "未知"}`,
    `证明随机数：${input.nonceOk ? "浏览器生成的 64 位十六进制，回显一致" : "回显不一致"}`,
    dcapText(focus?.item, bindingOk && input.accepted),
    debugText(focus?.item, input.accepted),
    `report_data 绑定：${bindingOk ? "浏览器独立计算一致" : "浏览器独立计算不一致"}`,
    gpuText(focus?.item, input.accepted),
    rsaText(focus?.item, input.accepted),
    `模型：${body?.model || "—"}`,
    `chute：${body?.chuteId || "—"}`,
    `实例：${winner?.item.instanceId || "没有可加密的实例"}`,
    focus?.item.mrtd ? `MRTD：${focus.item.mrtd}` : "MRTD：证明未返回",
    `未通过的实例：${dropped}`,
    reasonText(body?.reason),
  ].filter(Boolean);

  if (input.accepted && winner) {
    return {
      fingerprint: winner.reportDataHex || "—",
      detail: lines.join("\n"),
      claim: "Intel DCAP 状态 UpToDate，NVIDIA GPU 证明已通过。",
      inference: `Chutes · ${body?.model || "—"} · 实例 ${winner.item.instanceId} · Intel TDX + NVIDIA 机密计算`,
      passed: true,
    };
  }
  return {
    fingerprint: "尚未建立。当前是 Chutes 模式，没有改用演示飞地密钥。",
    detail: lines.join("\n"),
    claim: FAIL_CLAIM,
    inference: "Chutes 模式已打开，Intel TDX 与 NVIDIA 证明没有完成，没有调用模型。",
    passed: false,
  };
}

export async function assessChutesVerify(localNonce: string, body: ChutesVerifyWire | null) {
  const nonceOk = Boolean(body) && body?.provider === "chutes" && body.attestationNonce === localNonce;
  const reviewed: Reviewed[] = [];
  if (nonceOk && body) {
    for (const item of body.instances || []) {
      let quoteBytes: Uint8Array<ArrayBufferLike> = new Uint8Array();
      try {
        quoteBytes = item.quoteB64 ? b64ToBytes(item.quoteB64) : new Uint8Array();
      } catch {
        quoteBytes = new Uint8Array();
      }
      const decision = await decideInstance({
        confidentialCompute: body.confidentialCompute === true,
        inFailedList: item.inFailedList === true,
        attestationNonce: localNonce,
        e2ePubkeyB64: item.e2ePubkeyB64 || "",
        quoteBytes,
        dcapRan: item.dcapRan === true,
        dcapStatus: item.dcapStatus || "",
        debugDisabled: item.debugDisabled === true ? true : item.debugDisabled === false ? false : null,
        gpuRan: item.gpuRan === true,
        gpuOk: item.gpuOk === true,
        rsa: item.rsa === "passed" || item.rsa === "failed" ? item.rsa : "absent",
      });
      const reasons = [...decision.reasons];
      if (item.reportDataHex && decision.reportDataHex && item.reportDataHex !== decision.reportDataHex) {
        reasons.push("verifier-disagreement");
      }
      reviewed.push({
        item,
        reasons,
        accepted: decision.accepted && !reasons.includes("verifier-disagreement") && item.inFailedList !== true,
        bindingMatch: decision.bindingMatch,
        reportDataHex: decision.reportDataHex,
      });
    }
  }
  const winner = reviewed.find((row) => row.accepted);
  const accepted = Boolean(
    winner &&
      body?.confidentialCompute === true &&
      typeof winner.item.e2ePubkeyB64 === "string" &&
      winner.item.e2ePubkeyB64.length > 0 &&
      typeof winner.item.instanceId === "string",
  );
  const view = describeChutes({
    body: nonceOk ? body : { ...(body || {}), reason: body?.reason || "nonce-echo-mismatch" },
    reviewed,
    accepted,
    nonceOk,
  });
  const session: ChutesSession | null =
    accepted && winner && body
      ? {
          model: body.model || "",
          chuteId: body.chuteId || "",
          instanceId: winner.item.instanceId || "",
          e2ePubkeyB64: winner.item.e2ePubkeyB64 || "",
          view,
        }
      : null;
  return { accepted, session, view };
}
