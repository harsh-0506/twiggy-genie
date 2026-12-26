export async function* readEvents(body: ReadableStream<Uint8Array>) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done)
        throw new Error(
          "Connection interrupted. Check your cart and orders before trying again.",
        );
      pending += decoder.decode(value, { stream: true });
      const lines = pending.split("\n");
      pending = lines.pop()!;
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.type === "done") return;
        yield event;
      }
    }
  } finally {
    await reader.cancel();
  }
}
