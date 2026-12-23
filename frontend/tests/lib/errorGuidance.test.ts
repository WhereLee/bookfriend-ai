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

  it("includes retryable and status information in error details", () => {
    const error = new ApiError("busy", {
      code: "AGENT_BUSY",
      status: 409,
      retryable: true,
    });
    expect(errorDetail(error)).toBe("AGENT_BUSY · 可重试 · HTTP 409");
  });
});
