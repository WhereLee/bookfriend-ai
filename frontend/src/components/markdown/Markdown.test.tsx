import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Markdown } from "./Markdown";

const SAMPLE = `# 标题

这是 **加粗** 与 \`行内代码\`。

[安全链接](https://example.com/docs) 与 [危险链接](javascript:alert(1))。

![示意图](https://example.com/image.png)

<script>window.__xss = 1</script>
<img src="x" onerror="window.__xss = 2" />

> 引用内容

| 列 A | 列 B |
| --- | --- |
| 值 1 | 值 2 |

\`\`\`python
def greet(name: str) -> str:
    return f"你好，{name}"
\`\`\`
`;

describe("Markdown", () => {
  it("renders GFM headings, links, tables and highlighted code blocks", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const { container } = render(<Markdown content={SAMPLE} />);
    expect(screen.getByRole("heading", { level: 1, name: "标题" })).toBeInTheDocument();
    expect(screen.getByText("加粗").tagName).toBe("STRONG");
    expect(screen.getByText("行内代码").className).toBe("md-inline-code");
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(container.querySelector(".md-table-wrap")).not.toBeNull();
    expect(screen.getByText("引用内容").closest("blockquote")).not.toBeNull();

    const safeLink = screen.getByRole("link", { name: /安全链接/ });
    expect(safeLink).toHaveAttribute("href", "https://example.com/docs");
    expect(safeLink).toHaveAttribute("target", "_blank");
    expect(safeLink.getAttribute("rel")).toContain("noopener");
    expect(screen.getByText("危险链接").closest("a")).toBeNull();
    expect(container.querySelector('a[href*="javascript"]')).toBeNull();

    expect(container.querySelector("img")).toBeNull();
    const imageLink = screen.getByRole("link", { name: /图片：示意图/ });
    expect(imageLink).toHaveAttribute("href", "https://example.com/image.png");

    const codeBlock = container.querySelector(".code-block");
    expect(codeBlock).not.toBeNull();
    expect(codeBlock?.textContent).toContain('return f"你好，{name}"');
    expect(codeBlock?.querySelector(".code-block-lang")?.textContent).toBe("python");
    expect(codeBlock?.querySelector(".hljs-keyword")).not.toBeNull();

    const copyButton = screen.getByRole("button", { name: "复制代码" });
    await user.click(copyButton);
    expect(writeText).toHaveBeenCalledWith(
      'def greet(name: str) -> str:\n    return f"你好，{name}"',
    );
    expect(await screen.findByRole("button", { name: "已复制代码" })).toBeInTheDocument();
  });

  it("drops raw HTML and unsafe links without executing XSS payloads", () => {
    window.__xss = undefined;
    const { container } = render(<Markdown content={SAMPLE} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
    expect(window.__xss).toBeUndefined();
    expect(container.querySelector('a[href^="javascript"]')).toBeNull();
    expect(screen.queryByText("window.__xss = 1")).toBeNull();
  });

  it("renders nothing for empty content", () => {
    const { container } = render(<Markdown content="" />);
    expect(container).toBeEmptyDOMElement();
  });
});

declare global {
  interface Window {
    __xss?: number;
  }
}
