const { generate } = require('youtube-po-token-generator');

async function main() {
  const timeoutMs = Number(process.env.PO_TOKEN_TIMEOUT_MS || 8000);
  let timer;

  try {
    const result = await Promise.race([
      generate(),
      new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error(`PO token generation timed out after ${timeoutMs}ms`));
        }, timeoutMs);
      }),
    ]);

    clearTimeout(timer);

    const token =
      result?.poToken ||
      result?.po_token ||
      result?.token ||
      (typeof result === 'string' ? result : null);

    if (!token) {
      throw new Error('Generated result did not contain a poToken');
    }

    console.log(
      JSON.stringify({
        poToken: token,
        visitorData: result?.visitorData || result?.visitor_data || null,
      })
    );
  } catch (error) {
    clearTimeout(timer);
    console.error(JSON.stringify({ error: error.message || String(error) }));
    process.exit(1);
  }
}

main();