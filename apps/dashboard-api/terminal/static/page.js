(() => {
  const framed = window.top !== window;
  document.documentElement.classList.toggle("embedded", framed);
  let link = new URLSearchParams(location.search).get("link");
  let id = link ? null : new URLSearchParams(location.search).get("talk");
  const talkPath = () => "/open?talk=" + encodeURIComponent(id);
  history.replaceState(null, "", id ? talkPath() : "/open");
  document.addEventListener("DOMContentLoaded", () => {
    const get = selector => document.querySelector(selector);
    const form = get("form"), review = get("section"), screen = get("#screen");
    const retry = get("#retry"), approve = get("#approve"), logout = get("#logout");
    let dashboard, timer, socket, display, failures = 0;
    const delays = [1000, 2000, 5000, 10000];

    function state(name, message, detail = false) {
      const notice = get("#notice");
      notice.textContent = message;
      notice.hidden = framed && !detail && name !== "login" && name !== "approval";
      if (window.parent !== window && dashboard) {
        window.parent.postMessage({type:"state", state:name}, dashboard);
      }
    }

    function reset() {
      clearTimeout(timer);
      if (socket) {
        socket.onclose = null;
        socket.close();
        socket = null;
      }
      display?.dispose();
      display = null;
      form.hidden = review.hidden = screen.hidden = retry.hidden = get("#copy").hidden = true;
    }

    function login(message) {
      reset();
      logout.hidden = true;
      form.hidden = false;
      for (const control of form.elements) control.disabled = !link;
      state("login", link ? message : "登入已結束，請從儀表板重新開啟對話。");
    }

    function again(ended = false) {
      retry.hidden = false;
      retry.textContent = ended ? "接續這段對話" : "再試一次";
      retry.onclick = () => openTalk(!ended && !!id);
      if (!ended && failures < delays.length) {
        timer = setTimeout(retry.onclick, delays[failures++]);
      }
    }

    async function post(path, data) {
      const response = await fetch(path, {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(data), signal:AbortSignal.timeout(15000)
      });
      if (!response.ok) throw response.status;
      return response.json();
    }

    function showReview(result) {
      state("approval", result.reason === "擁有者尚未核准此專案"
        ? "這個專案還沒同意過" : result.reason);
      review.hidden = false;
      const info = result.review;
      const labels = {
        hooks:"自動執行的程式（hooks）", servers:"外部工具（MCP）",
        commands:"技能和指令裡的命令", files:"會記住內容的檔案",
        env:"環境變數", headers:"連線標頭", unresolved:"看不懂、不能放行的"
      };
      const groups = info ? [result.project] : [];
      if (info) {
        for (const [key, label] of Object.entries(labels)) {
          const rows = info[key].map(item => {
            const values = typeof item === "string" ? [item] : Object.values(item);
            return values.filter(value => value != null && String(value).trim()).join(" · ");
          }).filter(Boolean);
          if (rows.length) groups.push([label, ...rows].join("\n"));
        }
      }
      get("pre").textContent = groups.join("\n\n");
      if (framed) {
        get("#framed a").href = talkPath();
        get("#framed").hidden = false;
        retry.hidden = false;
        retry.textContent = "再試一次";
        retry.onclick = () => openTalk();
        return;
      }
      approve.hidden = !info || !!info.unresolved.length;
      approve.onclick = () => openTalk(false, info.fingerprint);
    }

    function connect() {
      const url = new URL("/talk/" + id, location.origin);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(url);
      socket.binaryType = "arraybuffer";
      socket.onopen = () => {
        screen.hidden = false;
        get("#copy").hidden = false;
        display = window.openScreen(screen, socket, get("#copy"));
        state("connected", "已連線");
      };
      socket.onmessage = event => {
        failures = 0;
        display.write(new Uint8Array(event.data));
      };
      socket.onclose = event => {
        reset();
        if (event.code === 4401) return login("登入已結束");
        if (event.code === 4409) return openTalk();
        if (event.code === 4410) {
          state("ended", "Claude Code 已經停了");
          return again(true);
        }
        const errors = {4403:"沒有權限",4404:"找不到這個對話",4429:"連線數已達上限",4500:"啟動失敗"};
        state("lost", errors[event.code] || "連線斷了，正在確認 Claude Code 還在不在", !!errors[event.code]);
        again();
      };
    }

    async function openTalk(reconnect = false, fingerprint, credentials) {
      reset();
      state("checking", "正在確認對話狀態");
      try {
        if (!dashboard) dashboard = (await (await fetch("/settings",
          {signal:AbortSignal.timeout(5000)})).json()).dashboard;
        if (!id) {
          if (!link) return login("");
          const result = await post(credentials ? "/login" : "/talk", {...credentials, link});
          id = result.id;
          link = null;
          history.replaceState(null, "", talkPath());
        }
        logout.hidden = false;
        const result = await post(fingerprint ? "/approve" : "/review", {id, fingerprint, reconnect});
        if (!result.ready) return showReview(result);
        if (result.running === false) {
          state("ended", "Claude Code 已經停了");
          return again(true);
        }
        connect();
      } catch (error) {
        if (error === 401) return login(credentials ? "登入失敗，請確認電子郵件和密碼。" : "請登入");
        if (error === 409) return state("denied", "密碼正確，但這個連結過期了，請從儀表板重新開啟", true);
        if (error === 429) return login("嘗試次數過多，請稍後再試。");
        if (error === 403 || error === 404) return state("denied", "無法開啟這個對話");
        state("offline", "連不到這台 Mac，不知道還在不在跑");
        again();
      }
    }

    form.onsubmit = event => {
      event.preventDefault();
      const credentials = Object.fromEntries(new FormData(form));
      form.reset();
      openTalk(false, undefined, credentials);
    };
    logout.onclick = async () => {
      reset();
      try {
        await post("/logout", {});
        login("");
      } catch {
        state("offline", "無法確認登出，請再試一次。", true);
      }
    };
    openTalk();
  });
})();
