const { generate } = require('youtube-po-token-generator');

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function generateWithTimeout(timeoutMs) {
  let timer;
  try {
    return await Promise.race([
      generate(),
      new Promise((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error(`PO token generation timed out after ${timeoutMs}ms`));
        }, timeoutMs);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

function extractTokenAndVisitor(result) {
  if (!result) return { token: null, visitorData: null };

  if (typeof result === 'string') {
    return { token: result.trim(), visitorData: null };
  }

  const token =
    result.poToken ||
    result.po_token ||
    result.token ||
    result.data?.poToken ||
    result.data?.token ||
    null;

  const visitorData =
    result.visitorData ||
    result.visitor_data ||
    result.data?.visitorData ||
    result.data?.visitor_data ||
    null;

  return {
    token: typeof token === 'string' ? token.trim() : null,
    visitorData: typeof visitorData === 'string' ? visitorData.trim() : null,
  };
}

async function main() {
  const timeoutMs = Number(process.env.PO_TOKEN_TIMEOUT_MS || 12000);
  const maxRetries = Number(process.env.PO_TOKEN_RETRIES || 2);

  let lastError = null;

  for (let attempt = 1; attempt <= maxRetries + 1; attempt++) {
    try {
      const result = await generateWithTimeout(timeoutMs);
      const { token, visitorData } = extractTokenAndVisitor(result);

      if (!token) {
        throw new Error('Generated result did not contain a valid poToken');
      }

      console.log(
        JSON.stringify({
          poToken: token,
          visitorData,
          attempt,
        })
      );
      process.exit(0);
    } catch (error) {
      lastError = error;
      if (attempt <= maxRetries) {
        await sleep(800 * attempt);
      }
    }
  }

  console.error(
    JSON.stringify({
      error: lastError ? lastError.message || String(lastError) : 'Unknown error',
    })
  );
  process.exit(1);
}

main();