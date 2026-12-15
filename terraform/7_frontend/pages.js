// Maps a page address to the file Next.js exported for it, so a refresh or a
// shared link opens that page instead of falling back to the home page.
function handler(event) {
  var request = event.request;
  var uri = request.uri;
  if (uri === '/' || uri.indexOf('.') !== -1) {
    return request; // the home page, and files such as /_next/static/... or /evals/latest.json
  }
  if (uri.charAt(uri.length - 1) === '/') {
    uri = uri.slice(0, -1);
  }
  if (/^\/accounts\/[^\/]+$/.test(uri)) {
    request.uri = '/accounts/%5Bid%5D.html'; // one exported page serves every account
  } else {
    request.uri = uri + '.html';
  }
  return request;
}
