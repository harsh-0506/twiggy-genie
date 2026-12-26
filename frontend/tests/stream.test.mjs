import test from "node:test";
import assert from "node:assert/strict";
import { readEvents } from "../.test-build/stream.js";
async function parse(text) {
  const stream = new ReadableStream({
    start(c) {
      for (const byte of new TextEncoder().encode(text))
        c.enqueue(Uint8Array.of(byte));
      c.close();
    },
  });
  return Array.fromAsync(readEvents(stream));
}
test("handles fragmented UTF-8 events", async () =>
  assert.deepEqual(
    await parse('{"type":"text","text":"₹200"}\n{"type":"done"}\n'),
    [{ type: "text", text: "₹200" }],
  ));
test("requires completion even after approval", async () =>
  assert.rejects(parse('{"type":"approval"}\n'), /interrupted/));
test("rejects malformed data", async () => assert.rejects(parse("bad\n")));
