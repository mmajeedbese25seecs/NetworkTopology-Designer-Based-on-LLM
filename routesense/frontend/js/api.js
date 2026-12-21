/* RouteSense API + WebSocket client */
(function (global) {
  const Api = {
    async request(path, opts = {}) {
      const res = await fetch(path, {
        headers: opts.body && !(opts.body instanceof FormData)
          ? { "Content-Type": "application/json", ...(opts.headers || {}) }
          : opts.headers,
        ...opts,
        body: opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string"
          ? JSON.stringify(opts.body)
          : opts.body,
      });
      let data = null;
      const ct = res.headers.get("content-type") || "";
      if (ct.includes("application/json")) {
        data = await res.json();
      } else {
        data = await res.text();
      }
      if (!res.ok) {
        const msg = (data && data.detail)
          ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))
          : (data && data.message) || res.statusText || "Request failed";
        const err = new Error(msg);
        err.status = res.status;
        err.data = data;
        throw err;
      }
      return data;
    },

    get: (path, params) => {
      const q = params ? "?" + new URLSearchParams(
        Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
      ).toString() : "";
      return Api.request(path + q);
    },

    post: (path, body) => Api.request(path, { method: "POST", body }),
    put: (path, body) => Api.request(path, { method: "PUT", body }),

    async pollJob(jobId, { onProgress, interval = 300, timeout = 60000 } = {}) {
      const start = Date.now();
      while (Date.now() - start < timeout) {
        const job = await Api.get(`/api/jobs/${jobId}`);
        if (onProgress) onProgress(job);
        if (job.status === "done") return job;
        if (job.status === "error") {
          throw new Error(job.error || "Job failed");
        }
        await new Promise((r) => setTimeout(r, interval));
      }
      throw new Error("Job timed out");
    },

    connectSurveyWS(surveyId, handlers = {}) {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/ws/survey/${surveyId}`);
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (handlers.onMessage) handlers.onMessage(msg);
          if (msg.type === "reading" && handlers.onReading) handlers.onReading(msg);
        } catch (_) { /* ignore */ }
      };
      ws.onopen = () => handlers.onOpen && handlers.onOpen();
      ws.onclose = () => handlers.onClose && handlers.onClose();
      ws.onerror = (e) => handlers.onError && handlers.onError(e);
      // keepalive
      const ping = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send("ping");
      }, 20000);
      ws.addEventListener("close", () => clearInterval(ping));
      return ws;
    },
  };

  global.RSApi = Api;
})(window);
