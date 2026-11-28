/* The browser and executable transport tests use exactly this request policy. */
(function (root, factory) {
  "use strict";
  const policy = factory();
  if (typeof module === "object" && module.exports) module.exports = policy;
  else root.HeatShieldSwaggerPolicy = policy;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  function createInterceptor(config, locationHref) {
    const location = new URL(locationHref);
    const contract = new URL(config.url, locationHref);
    if (contract.origin !== location.origin || contract.username || contract.password || contract.search || contract.hash) {
      throw new Error("Only the local API contract is allowed.");
    }
    const operations = (config.operations || []).map(operation => ({
      ...operation,
      pattern: new RegExp("^" + operation.path.split(/(\{[^}]+\})/).map(part =>
        part.startsWith("{") ? "[0-9]+" : part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
      ).join("") + "$"),
      method: operation.method.toUpperCase(),
      query: new Set(operation.query || []),
    }));
    return function requestInterceptor(request) {
      if (typeof request.url !== "string" || /[\\\u0000-\u0020\u007f]/.test(request.url)) {
        throw new Error("Invalid API request target.");
      }
      const target = new URL(request.url, locationHref);
      if (target.origin !== location.origin || target.username || target.password || target.hash) {
        throw new Error("Only same-origin API requests are allowed.");
      }
      const method = (request.method || "GET").toUpperCase();
      const isContract = target.href === contract.href && method === "GET";
      const operation = operations.find(entry => entry.method === method && entry.pattern.test(target.pathname));
      if (!isContract && (config.interactive !== true || !operation)) {
        throw new Error("This request is outside the documented API.");
      }
      if (!isContract && [...target.searchParams.keys()].some(name => !operation.query.has(name))) {
        throw new Error("Only documented query parameters are allowed.");
      }
      const headers = new Headers(request.headers || {});
      request.headers = {Accept: headers.get("Accept") || "application/json"};
      if (!isContract && headers.has("Content-Type")) request.headers["Content-Type"] = headers.get("Content-Type");
      if (!isContract && operation.protected && headers.has("Authorization")) {
        request.headers.Authorization = headers.get("Authorization");
      }
      request.url = target.href;
      request.method = method;
      request.credentials = "omit";
      request.redirect = "error";
      return request;
    };
  }
  return Object.freeze({createInterceptor});
});
