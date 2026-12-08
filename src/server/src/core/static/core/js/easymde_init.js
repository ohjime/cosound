// Mounts EasyMDE on admin textareas rendered by core.post_widgets.EasyMDEWidget.
// toolbar/autoDownloadFontAwesome are off so the admin makes zero external
// requests; side-by-side preview is still available via Cmd/Ctrl-P.
document.addEventListener("DOMContentLoaded", () => {
  document
    .querySelectorAll("textarea[data-easymde]:not([data-easymde-mounted])")
    .forEach((el) => {
      el.setAttribute("data-easymde-mounted", "true");
      const editor = new EasyMDE({
        element: el,
        spellChecker: false,
        status: false,
        minHeight: "320px",
        toolbar: false,
        autoDownloadFontAwesome: false,
        forceSync: el.dataset.playerBio === "true" || Boolean(el.dataset.postPreviewUrl),
      });
      if (el.dataset.playerBio === "true") installBioMediaButtons(editor, el);
      if (el.dataset.postPreviewUrl) installPostPreview(editor, el);
    });
});

function installBioMediaButtons(editor, textarea) {
  const bar = document.createElement("div");
  bar.className = "mb-2 flex flex-wrap gap-2";
  const addButton = (label, makeMarkdown) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "rounded-default border border-base-300 px-3 py-1.5 text-sm font-medium dark:border-base-700";
    button.textContent = label;
    button.addEventListener("click", () => {
      const source = window.prompt(label === "Embed image" ? "HTTPS image URL" : "YouTube URL or direct HTTPS MP4/WebM URL");
      if (!source) return;
      let url;
      try {
        url = new URL(source.trim());
        if (url.protocol !== "https:" || url.username || url.password) throw new Error();
      } catch {
        window.alert("Enter a valid HTTPS link.");
        return;
      }
      const markdown = makeMarkdown(url);
      if (!markdown) return;
      editor.codemirror.replaceSelection("\n\n" + markdown + "\n\n");
      editor.codemirror.focus();
    });
    bar.append(button);
  };
  const cleanCaption = (label) => window.prompt(label)?.replace(/[\r\n"]/g, "").trim() || "";
  addButton("Embed image", (url) => {
    const description = cleanCaption("Image description for screen readers (optional)").replace(/[\[\]\\]/g, "");
    return `![${description}](<${url.href}>)`;
  });
  addButton("Embed video", (url) => {
    const host = url.hostname.toLowerCase();
    let id = "";
    if (host === "youtu.be") id = url.pathname.split("/")[1];
    if (["youtube.com", "www.youtube.com", "m.youtube.com", "www.youtube-nocookie.com"].includes(host)) {
      id = url.searchParams.get("v") || url.pathname.match(/^\/(?:shorts|embed|live)\/([^/]+)/)?.[1] || "";
    }
    if (/^[\w-]{11}$/.test(id)) {
      const caption = cleanCaption("Video caption (optional)");
      return `[[youtube id="${id}"${caption ? ` caption="${caption}"` : ""}]]`;
    }
    if (/\.(mp4|webm)$/i.test(url.pathname)) {
      const caption = cleanCaption("Video caption (optional)");
      return `[[video url="${url.href.replaceAll('"', "%22")}"${caption ? ` caption="${caption}"` : ""}]]`;
    }
    window.alert("Use a YouTube link or a direct link ending in .mp4 or .webm.");
    return "";
  });
  textarea.before(bar);
}

function installPostPreview(editor, textarea) {
  const form = textarea.form;
  if (!form) return;
  const fields = ["title", "title_font", "title_size", "font_family", "greeting_style", "article_alignment", "greeting_alignment", "article_font_size"];
  const panel = document.createElement("section");
  panel.className = "mt-4 rounded-default border border-base-300 p-3 dark:border-base-700";
  const title = document.createElement("h3");
  title.className = "mb-2 font-semibold";
  title.textContent = "Live post description preview";
  const notice = document.createElement("p");
  notice.className = "text-sm";
  notice.setAttribute("role", "status");
  const frame = document.createElement("iframe");
  frame.title = "Live post description preview";
  frame.className = "w-full rounded-default bg-white";
  frame.style.height = "270px";
  frame.setAttribute("sandbox", "allow-same-origin");
  panel.append(title, notice, frame);
  editor.codemirror.getWrapperElement().after(panel);

  let timer, controller;
  const update = async () => {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    const payload = new FormData();
    payload.set("article", editor.value());
    if (textarea.dataset.postPreviewDate) payload.set("publication_date", textarea.dataset.postPreviewDate);
    for (const field of fields) {
      const input = form.elements.namedItem(field);
      if (input) payload.set(field, input.value);
    }
    try {
      const response = await fetch(textarea.dataset.postPreviewUrl, {
        method: "POST",
        headers: { "X-CSRFToken": form.elements.namedItem("csrfmiddlewaretoken").value },
        body: payload,
        signal,
      });
      if (!response.ok || response.redirected) throw new Error();
      const html = await response.text();
      if (signal.aborted) return;
      frame.srcdoc = html;
      notice.textContent = "";
    } catch {
      if (!signal.aborted) notice.textContent = "Preview unavailable. Check the font size and alignment, then try again.";
    }
  };
  const schedule = () => {
    controller?.abort();
    clearTimeout(timer);
    timer = setTimeout(update, 280);
  };
  editor.codemirror.on("change", schedule);
  for (const field of fields) {
    form.elements.namedItem(field)?.addEventListener("input", schedule);
    form.elements.namedItem(field)?.addEventListener("change", schedule);
  }
  schedule();
}
