const ALLOWED_PRESETS = new Set(['today', 'yesterday', '7d', '30d', 'month', 'custom']);

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET(request: Request) {
  const serviceToken = process.env.ANALYTICS_SERVICE_API_KEY;
  const userUid = process.env.COLLEGE_VIDYA_USER_UID;
  const aggregatorBaseUrl = (
    process.env.ANALYTICS_AGGREGATOR_URL || 'https://service.monade.ai/analytics'
  ).replace(/\/$/, '');

  if (!serviceToken || !userUid) {
    return Response.json(
      { error: 'College Vidya analytics is not configured' },
      { status: 503 },
    );
  }

  const incoming = new URL(request.url);
  const requestedPreset = incoming.searchParams.get('preset') || '30d';
  const preset = ALLOWED_PRESETS.has(requestedPreset) ? requestedPreset : '30d';
  const upstream = new URL(`${aggregatorBaseUrl}/api/v1/analytics/dashboard`);
  upstream.searchParams.set('user_uid', userUid);
  upstream.searchParams.set('client', 'college-vidya');
  upstream.searchParams.set('preset', preset);
  upstream.searchParams.set('timezone', 'Asia/Kolkata');

  if (preset === 'custom') {
    const startDate = incoming.searchParams.get('startDate');
    const endDate = incoming.searchParams.get('endDate');
    if (startDate) upstream.searchParams.set('startDate', startDate);
    if (endDate) upstream.searchParams.set('endDate', endDate);
  }

  try {
    const response = await fetch(upstream, {
      headers: {
        Accept: 'application/json',
        'x-api-key': serviceToken,
      },
      cache: 'no-store',
      signal: AbortSignal.timeout(30_000),
    });

    if (!response.ok) {
      console.error('Analytics aggregator request failed', {
        status: response.status,
        statusText: response.statusText,
      });
      return Response.json(
        { error: 'Analytics service is temporarily unavailable' },
        { status: 502 },
      );
    }

    const payload = await response.json();
    return Response.json(payload, {
      headers: {
        'Cache-Control': response.headers.get('cache-control')
          || 'private, max-age=300, stale-while-revalidate=900',
      },
    });
  } catch (error) {
    console.error('Analytics aggregator request failed', {
      message: error instanceof Error ? error.message : String(error),
    });
    return Response.json(
      { error: 'Analytics service is temporarily unavailable' },
      { status: 502 },
    );
  }
}
