import { describe, expect, it } from "vitest";

import {
  CITATION_MARKER,
  normalizeCitationSyntax,
  parseCitationHref,
  stripCitationLinks,
} from "@/lib/citations";

describe("citations", () => {
  it("parses single-line and ranged citation hrefs", () => {
    expect(parseCitationHref("cite:36:237")).toEqual({
      seq: 36,
      startLine: 237,
      endLine: 237,
    });
    expect(parseCitationHref("cite:36:237-239")).toEqual({
      seq: 36,
      startLine: 237,
      endLine: 239,
    });
  });

  it("rejects malformed or unsafe citation hrefs", () => {
    for (const href of [
      "cite:0:1",
      "cite:1:0",
      "cite:1:5-3",
      "cite:1:2:3",
      "https://example.com",
      "javascript:alert(1)",
      "",
    ]) {
      expect(parseCitationHref(href)).toBeNull();
    }
  });

  it("strips citation links and raw bracket markers when copying text", () => {
    expect(
      stripCitationLinks("他说[“我收了你做徒儿罢”](cite:36:237)，又说[转述](cite:26:221-223)。"),
    ).toBe("他说“我收了你做徒儿罢”，又说转述。");
    expect(stripCitationLinks("当世独步[cite:18:25]，并世无双[cite:31:325-327]")).toBe(
      "当世独步，并世无双",
    );
    expect(stripCitationLinks("保留[普通链接](https://example.com)与[坏标记](cite:x:y)")).toBe(
      "保留[普通链接](https://example.com)与[坏标记](cite:x:y)",
    );
  });

  it("normalizes raw bracket citation markers outside code fences", () => {
    expect(normalizeCitationSyntax("独步[cite:18:25]。")).toBe(
      `独步[${CITATION_MARKER}](cite:18:25)。`,
    );
    expect(normalizeCitationSyntax("```\n[cite:18:25]\n```")).toBe("```\n[cite:18:25]\n```");
    expect(normalizeCitationSyntax("坏标记[cite:x:y]保留")).toBe("坏标记[cite:x:y]保留");
  });

  it("collapses a repeated quote immediately followed by a citation link", () => {
    const text =
      "小说明说这套掌法“乃洪七公生平绝学，一半得自师授，一半是自行参悟出来，虽然招数有限”" +
      "[“这降龙十八掌乃洪七公生平绝学，一半得自师授，一半是自行参悟出来”](cite:13:271)。";
    expect(normalizeCitationSyntax(text)).toBe(
      "小说明说这套掌法[“乃洪七公生平绝学，一半得自师授，一半是自行参悟出来，虽然招数有限”](cite:13:271)。",
    );
  });
});
