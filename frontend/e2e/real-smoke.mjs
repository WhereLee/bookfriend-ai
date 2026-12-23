/* global process, console, document, setTimeout */
import { writeFileSync } from "node:fs";

import { chromium } from "@playwright/test";

function parseArgs(argv) {
  const values = {};
  for (let index = 0; index < argv.length; index += 1) {
    const key = argv[index];
    if (!key.startsWith("--")) continue;
    const next = argv[index + 1];
    if (next === undefined || next.startsWith("--")) {
      values[key.slice(2)] = true;
      continue;
    }
    values[key.slice(2)] = next;
    index += 1;
  }
  return values;
}

const args = parseArgs(process.argv.slice(2));
const baseUrl = String(args["base-url"] || "http://127.0.0.1:8000");
const bookTitle = String(args["book-title"] || "");
const question = String(args["question"] || "");
const timeoutMs = Number(args["timeout-ms"] || "180000");
const expectText = args.expect ? String(args.expect) : "";
const outputJson = args["output-json"] ? String(args["output-json"]) : "";

async function waitForAnswer(page, deadline) {
  let stableSince = 0;
  let previousFingerprint = "";
  while (Date.now() < deadline) {
    const snapshot = await page.evaluate(() => {
      const assistants = Array.from(
        document.querySelectorAll("article.message.assistant:not(.streaming)"),
      );
      return {
        threadState: document.querySelector(".topbar")?.getAttribute("data-thread-state") || "",
        streaming: Boolean(document.querySelector('[data-testid="streaming-message"]')),
        userMessages: document.querySelectorAll("article.message.user").length,
        assistants: assistants.map((node) => node.innerText.trim()),
        toolCards: document.querySelectorAll(".tool-card").length,
        citations: document.querySelectorAll("button.citation-link, button.citation-marker").length,
      };
    });
    const last = snapshot.assistants.at(-1) || "";
    const fingerprint = [
      snapshot.threadState,
      snapshot.streaming,
      snapshot.userMessages,
      snapshot.assistants.length,
      last.length,
      snapshot.toolCards,
      snapshot.citations,
    ].join("|");
    const ready =
      snapshot.threadState === "idle" &&
      !snapshot.streaming &&
      snapshot.userMessages >= 1 &&
      snapshot.assistants.length >= 1 &&
      last.length > 0;
    if (ready && fingerprint === previousFingerprint) {
      if (!stableSince) stableSince = Date.now();
      if (Date.now() - stableSince >= 400) {
        return { ...snapshot, answer: last };
      }
    } else {
      stableSince = 0;
    }
    previousFingerprint = fingerprint;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error("timeout waiting for final assistant answer");
}

async function main() {
  if (!bookTitle) throw new Error("--book-title is required");
  if (!question) throw new Error("--question is required");
  const launchOptions = {
    headless: true,
    args: ["--disable-gpu"],
  };
  if (process.env.REAL_SMOKE_EXECUTABLE) {
    launchOptions.executablePath = process.env.REAL_SMOKE_EXECUTABLE;
  } else {
    launchOptions.channel = process.env.REAL_SMOKE_CHANNEL || "chrome";
  }
  const browser = await chromium.launch(launchOptions);
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(`console: ${message.text()}`);
  });
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  const started = Date.now();
  try {
    await page.goto(`${baseUrl}/`, { waitUntil: "networkidle" });
    await page.locator("#bookshelf-main").waitFor({ state: "visible", timeout: 20000 });
    await page.getByRole("button", { name: `打开《${bookTitle}》` }).click();
    await page.locator("main#conversation-region").waitFor({ state: "visible", timeout: 20000 });
    await page.getByTestId("welcome").waitFor({ state: "visible", timeout: 20000 });
    const composer = page.locator("#composer-input");
    await composer.waitFor({ state: "visible", timeout: 10000 });
    await page.waitForFunction(
      () => {
        const element = document.querySelector("#composer-input");
        return Boolean(element) && !element.disabled;
      },
      null,
      { timeout: 15000 },
    );
    await composer.fill(question);
    await composer.press("Enter");
    await page.waitForFunction(
      () => document.querySelectorAll("article.message.user").length >= 1,
      null,
      { timeout: 30000 },
    );
    const final = await waitForAnswer(page, Date.now() + timeoutMs);
    const answer = String(final.answer || "");
    const result = {
      ok: errors.length === 0 && Boolean(answer) && (!expectText || answer.includes(expectText)),
      url: page.url(),
      elapsedMs: Date.now() - started,
      userMessages: final.userMessages,
      assistantCount: final.assistants.length,
      toolCards: final.toolCards,
      citations: final.citations,
      answer: answer.slice(0, 1200),
      expectedSubstring: expectText || null,
      errors,
    };
    if (outputJson) writeFileSync(outputJson, JSON.stringify(result, null, 2), "utf-8");
    console.log("REAL_SMOKE_RESULT " + JSON.stringify(result));
    if (outputJson) console.log(`REAL_SMOKE_OUTPUT ${outputJson}`);
    if (!result.ok) process.exitCode = 1;
  } catch (error) {
    const result = {
      ok: false,
      url: page.url(),
      elapsedMs: Date.now() - started,
      answer: "",
      errors,
      error: error instanceof Error ? error.message : String(error),
    };
    if (outputJson) writeFileSync(outputJson, JSON.stringify(result, null, 2), "utf-8");
    console.error("REAL_SMOKE_ERROR " + JSON.stringify(result));
    process.exitCode = 1;
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
