window.openScreen = (node, socket, copy) => {
  const activate = (event, text) => {
    if (!event.isTrusted || !/^https:\/\//i.test(text)) return;
    const url = new URL(text);
    if (url.protocol === "https:") window.open(url.href, "_blank", "noopener,noreferrer");
  };
  const term = new Terminal({
    fontFamily:'Menlo, "PingFang TC", monospace', fontSize:14, lineHeight:1.2,
    scrollback:0, macOptionClickForcesSelection:true, linkHandler:{activate},
    theme:{background:"#141917",foreground:"#eff4ef",cursor:"#d9ebdc",
      blue:"#9ecab2",brightBlue:"#ceebd7",magenta:"#b8c7ad",brightMagenta:"#def0d2"}
  });
  term.parser.registerOscHandler(52, () => true);
  term.registerLinkProvider({
    provideLinks(y, done) {
      const line = term.buffer.active.getLine(y - 1);
      if (!line) return done([]);
      let text = "";
      const cols = [];
      for (let i = 0; i < line.length; i++) {
        const cell = line.getCell(i);
        if (!cell.getWidth()) continue;
        const chars = cell.getChars() || " ";
        text += chars;
        for (let j = 0; j < chars.length; j++) cols.push(i + 1);
      }
      done(Array.from(text.matchAll(/https:\/\/[^\s<>"']+/gi), match => ({
        text:match[0], activate, range:{start:{x:cols[match.index],y},
          end:{x:cols[match.index + match[0].length - 1],y}}
      })));
    }
  });
  term.open(node);
  const send = frame => {
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(frame));
  };
  term.onData(data => {
    let part = "";
    for (const char of data) {
      part += char;
      if (part.length >= 10000) {
        send({t:"i", d:part});
        part = "";
      }
    }
    if (part) send({t:"i", d:part});
  });
  copy.disabled = true;
  term.onSelectionChange(() => { copy.disabled = !term.hasSelection(); });
  copy.onclick = () => navigator.clipboard.writeText(term.getSelection());
  // An offscreen terminal may render its first cell after the resize event.
  let pending;
  function fit() {
    if (!pending) return;
    const cell = term._core._renderService.dimensions.css.cell;
    if (!cell.width || !cell.height) return;
    const c = Math.max(20, Math.min(400, Math.floor(pending.width / cell.width)));
    const r = Math.max(5, Math.min(200, Math.floor(pending.height / cell.height)));
    pending = null;
    term.resize(c, r);
    send({t:"s", c, r});
  }
  const render = term.onRender(fit);
  const resize = new ResizeObserver(([entry]) => {
    pending = entry.contentRect;
    fit();
  });
  resize.observe(node);
  term.focus();
  return {
    write:bytes => term.write(bytes),
    dispose() {
      resize.disconnect();
      render.dispose();
      copy.onclick = null;
      term.dispose();
      node.replaceChildren();
    }
  };
};
