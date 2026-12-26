import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { Markdown } from "@/components/markdown/Markdown";
import { MARKDOWN_SAMPLE } from "../support/fixtures";
describe("Markdown safety and rendering", () => {
  it("renders GFM headings, tables and highlighted code with a safe copy button", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const { container } = render(<Markdown content={MARKDOWN_SAMPLE} />);
    expect(screen.getByRole("heading", { level: 1, name: "标题" })).toBeInTheDocument();
    expect(screen.getByText("加粗").tagName).toBe("STRONG");
    expect(screen.getByRole("table")).toBeInTheDocument();
    const safeLink = screen.getByRole("link", { name: /安全链接/ });
    expect([
      safeLink.getAttribute("href"),
      safeLink.getAttribute("target"),
      safeLink.getAttribute("rel")?.includes("noopener"),
    ]).toEqual(["https://example.com/docs", "_blank", true]);
    expect(screen.getByText("危险链接").closest("a")).toBeNull();
    expect(screen.getByRole("link", { name: /图片：示意图/ })).toHaveAttribute(
      "href",
      "https://example.com/image.png",
    );
    expect(container.querySelector("img")).toBeNull();
    await user.click(screen.getByRole("button", { name: "复制代码" }));
    expect(writeText).toHaveBeenCalledWith(
      'def greet(name: str) -> str:\n    return f"你好，{name}"',
    );
    expect(await screen.findByRole("button", { name: "已复制代码" })).toBeInTheDocument();
  });
  it("drops raw HTML and unsafe links without executing XSS payloads", () => {
    window.__xss = undefined;
    const { container } = render(<Markdown content={MARKDOWN_SAMPLE} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
    expect(window.__xss).toBeUndefined();
  });
  it("drops data/file/relative URLs and renders remote images as links only", () => {
    const content = [
      "[data](data:text/html,<script>alert(1)</script>)",
      "[file](file:///etc/passwd)",
      "[relative](/local/path)",
      "[ftp](ftp://example.com/x)",
      "![远端图](https://example.com/a.png)",
      "![坏图](javascript:alert(1))",
    ].join("\n\n");
    const { container } = render(<Markdown content={content} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelectorAll("a")).toHaveLength(1);
    expect(screen.getByRole("link", { name: /远端图/ })).toHaveAttribute(
      "href",
      "https://example.com/a.png",
    );
  });
  it("renders nothing for empty content and uses no raw HTML injection in renderers", () => {
    expect(render(<Markdown content="" />).container).toBeEmptyDOMElement();
    const root = process.cwd();
    for (const file of [
      "src/components/markdown/Markdown.tsx",
      "src/components/markdown/CodeBlock.tsx",
      "src/components/tool/ToolViews.tsx",
    ]) {
      const source = readFileSync(join(root, file), "utf8");
      expect(source, file).not.toContain("dangerouslySetInnerHTML");
      expect(source, file).not.toContain("rehype-raw");
      expect(source, file).not.toMatch(/innerHTML\s*=/);
    }
  });
  it("repairs CJK bold delimiters before adjacent text while preserving code", () => {
    const content = [
      "**但王重阳早就把他看穿了。**师兄给他的判词是另一回事。",
      "",
      "`**窗口。**下一句`",
      "",
      "```",
      "**代码。**仍原样",
      "```",
    ].join("\n");
    const { container } = render(<Markdown content={content} />);
    expect(container.querySelector("strong")?.textContent).toBe("但王重阳早就把他看穿了。");
    expect(container.textContent).not.toContain("**但王重阳");
    const code = container.querySelector("code.md-inline-code");
    expect(code?.textContent).toBe("**窗口。**下一句");
    expect(container.querySelector("pre")?.textContent).toContain("**代码。**仍原样");
  });
});
declare global {
  interface Window {
    __xss?: number;
  }
}
