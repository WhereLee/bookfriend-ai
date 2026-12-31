import { describe, expect, it } from "vitest";
import { ApiError } from "@/api/client";
import { errorDetail, errorGuidance } from "@/lib/errorGuidance";

describe("error guidance", () => {
  it("maps known error codes to actionable hints", () => {
    const auth = new ApiError("bad key", {
      code: "AUTH",
      status: 401,
      retryable: false,
    });
    expect(errorGuidance(auth)).toContain("API Key");
    expect(errorDetail(auth)).toContain("AUTH");
    expect(errorDetail(auth)).toContain("HTTP 401");
    expect(errorDetail(auth)).toContain("API Key");

    expect(errorGuidance({ code: "QUOTA", status: 402 })).toContain("额度");
    expect(errorGuidance({ code: "MODEL_NOT_CONFIGURED", status: 503 })).toContain(".env");
    expect(errorGuidance({ code: "CONTEXT_WINDOW_EXCEEDED", status: 400 })).toContain("压缩");
    expect(errorGuidance({ code: "SOMETHING", status: 503 })).toContain("模型服务");
    expect(errorGuidance({ code: "SOMETHING", status: 500 })).toContain("日志");
    expect(errorGuidance({ code: "SOMETHING", status: 400 })).toBeUndefined();
  });

  it("gives actionable advice for AGENT_BUSY and includes it in error details", () => {
    const error = new ApiError("busy", {
      code: "AGENT_BUSY",
      status: 409,
      retryable: true,
    });
    // 契约：运行中遇到 409 AGENT_BUSY 时给出中文可操作建议（等待完成或先停止再试）。
    const guidance = errorGuidance(error);
    expect(guidance).toBeTruthy();
    expect(guidance).toMatch(/等待|停止/);
    const detail = errorDetail(error);
    expect(detail).toContain("AGENT_BUSY");
    expect(detail).toContain("可重试");
    expect(detail).toContain("HTTP 409");
    expect(detail).toContain(guidance as string);
    expect(detail).toBe(`AGENT_BUSY · 可重试 · HTTP 409 · ${guidance}`);
  });

  it("keeps unknown non-retryable statuses without invented advice", () => {
    expect(errorGuidance({ code: "SOMETHING", status: 409 })).toBeUndefined();
    expect(errorGuidance({ code: "AGENT_BUSY" })).toMatch(/等待|停止/);
  });

  it("uses cloud-specific guidance only when the cloud subscription is connected", () => {
    const auth = { code: "AUTH", status: 401, retryable: false };
    const quota = { code: "QUOTA", status: 402, retryable: false };
    expect(errorGuidance(auth, { cloudConnected: true })).toContain("云端服务");
    expect(errorGuidance(quota, { cloudConnected: true })).toContain("云端额度不足");
    expect(
      errorGuidance({ code: "STREAM_CLOSED", status: 502 }, { cloudConnected: true }),
    ).toContain("云端连接中断");
    expect(errorGuidance({ code: "CLOUD_AUTH_FAILED", status: 401 })).toContain("云端服务");
    expect(errorGuidance(auth, { cloudConnected: false })).toContain("API Key");
    expect(errorGuidance(quota, { cloudConnected: false })).toContain("供应商");
    expect(errorDetail(auth, { cloudConnected: true })).toContain("云端服务");
  });
});
