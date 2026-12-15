/* Djanki — progressive enhancement.
 *
 * The server renders every page in full. This file adds the things that make
 * writing and browsing feel immediate without becoming a second application:
 * a remembered light/dark theme, a mobile navigation drawer, heading anchors
 * and the margin outline, History API navigation, the editor toolbar and
 * preview, upload drag-and-drop, removable property rows, and header
 * search suggestions from the OpenSearch API.
 *
 * Every feature degrades to a working plain page when this file is absent.
 */

(function () {
  "use strict";

  var FRAGMENT_HEADER = "X-Djanki-Fragment";
  var THEME_KEY = "djanki-theme";

  /* ---------------------------------------------------------------------- *
   * Theme
   * ---------------------------------------------------------------------- */

  /** Apply a theme and remember it; the button reflects the current value. */
  function applyTheme(theme, remember) {
    document.documentElement.setAttribute("data-theme", theme);
    document.querySelectorAll("[data-theme-toggle]").forEach(function (button) {
      button.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
    });
    if (remember) {
      try {
        window.localStorage.setItem(THEME_KEY, theme);
      } catch (error) {
        /* A private window may refuse storage; the theme still applies. */
      }
    }
  }

  /** Wire the header theme button. */
  function initTheme() {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    if (buttons.length === 0) {
      return;
    }
    var current =
      document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    applyTheme(current, false);

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        var next =
          document.documentElement.getAttribute("data-theme") === "dark"
            ? "light"
            : "dark";
        applyTheme(next, true);
      });
    });

    if (window.matchMedia) {
      var query = window.matchMedia("(prefers-color-scheme: dark)");
      var onChange = function (event) {
        var stored = null;
        try {
          stored = window.localStorage.getItem(THEME_KEY);
        } catch (error) {
          stored = null;
        }
        if (!stored) {
          applyTheme(event.matches ? "dark" : "light", false);
        }
      };
      if (query.addEventListener) {
        query.addEventListener("change", onChange);
      }
    }
  }

  /* ---------------------------------------------------------------------- *
   * Disclosures (navigation drawer, account and action menus)
   * ---------------------------------------------------------------------- */

  /** The disclosure elements currently in the document. */
  function openPanels() {
    return document.querySelectorAll(".nav-drawer, .user-menu, .action-menu");
  }

  /** Close a disclosure when the reader clicks elsewhere or presses Escape. */
  function initDisclosures() {
    document.addEventListener("click", function (event) {
      openPanels().forEach(function (panel) {
        if (panel.open && !panel.contains(event.target)) {
          panel.open = false;
        }
      });
      var link = event.target.closest ? event.target.closest(".nav-drawer__panel a") : null;
      if (link) {
        var drawer = link.closest(".nav-drawer");
        if (drawer) {
          drawer.open = false;
        }
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") {
        return;
      }
      openPanels().forEach(function (panel) {
        if (panel.open) {
          panel.open = false;
        }
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Search shortcut
   * ---------------------------------------------------------------------- */

  /** Focus the site search with "/" the way documentation sites do. */
  function initSearchShortcut() {
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      var target = event.target;
      var tag = target && target.tagName ? target.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable) {
        return;
      }
      var input = document.getElementById("site-search");
      if (!input) {
        return;
      }
      event.preventDefault();
      input.focus();
      input.select();
    });
  }

  /* ---------------------------------------------------------------------- *
   * Outline
   * ---------------------------------------------------------------------- */

  /** Turn heading text into a stable, URL-safe anchor. */
  function slugify(text) {
    var slug = text
      .normalize("NFC")
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, "-")
      .replace(/^-+|-+$/g, "");
    return slug || "section";
  }

  /** Build one outline entry for a heading. */
  function buildItem(heading) {
    var item = document.createElement("li");
    item.className = "outline__item outline__item--" + heading.tagName.toLowerCase();
    var link = document.createElement("a");
    link.className = "outline__link";
    link.href = "#" + heading.id;
    link.textContent = heading.textContent;
    item.appendChild(link);
    return item;
  }

  /** Fill every outline container with the page's current headings. */
  function renderOutlines(headings) {
    document.querySelectorAll("[data-outline-list]").forEach(function (list) {
      list.textContent = "";
      headings.forEach(function (heading) {
        list.appendChild(buildItem(heading));
      });
    });
  }

  /** Mark the link whose section currently occupies the reading position. */
  function trackCurrentSection(headings) {
    if (!("IntersectionObserver" in window)) {
      return;
    }
    var links = new Map();
    document.querySelectorAll(".outline__link").forEach(function (link) {
      links.set(link.getAttribute("href").slice(1), link);
    });
    if (links.size === 0) {
      return;
    }

    var visible = new Set();
    var observer = new IntersectionObserver(
      function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting) {
            visible.add(entry.target.id);
          } else {
            visible.delete(entry.target.id);
          }
        });

        var currentId = null;
        for (var i = 0; i < headings.length; i += 1) {
          if (visible.has(headings[i].id)) {
            currentId = headings[i].id;
            break;
          }
        }
        if (currentId === null) {
          return;
        }
        links.forEach(function (link, id) {
          if (id === currentId) {
            link.setAttribute("aria-current", "true");
          } else {
            link.removeAttribute("aria-current");
          }
        });
      },
      { rootMargin: "-15% 0px -70% 0px", threshold: 0 }
    );
    headings.forEach(function (heading) {
      observer.observe(heading);
    });
  }

  /** Give headings ids and expose them through the outline containers. */
  function initOutline() {
    var body = document.querySelector("[data-page-body]");
    if (!body) {
      return;
    }

    var headings = Array.prototype.slice
      .call(body.querySelectorAll("h2, h3"))
      .filter(function (heading) {
        return heading.textContent.trim() !== "";
      });

    // Three headings is the point where an outline earns its place.
    if (headings.length < 3) {
      var disclosure = document.querySelector("[data-outline-disclosure]");
      if (disclosure) {
        disclosure.remove();
      }
      return;
    }

    var used = new Map();
    headings.forEach(function (heading) {
      var base = slugify(heading.textContent);
      var count = used.get(base) || 0;
      used.set(base, count + 1);
      heading.id = count === 0 ? base : base + "-" + (count + 1);
    });

    document.querySelectorAll(".doc--outlined").forEach(function (doc) {
      doc.classList.add("doc--has-outline");
    });

    renderOutlines(headings);
    trackCurrentSection(headings);

    var disclosure = document.querySelector("[data-outline-disclosure]");
    if (disclosure) {
      disclosure.hidden = false;
    }
  }

  /* ---------------------------------------------------------------------- *
   * History API navigation
   * ---------------------------------------------------------------------- */

  var inFlight = 0;

  /** Should this click be handled here instead of by the browser? */
  function isEligible(link, event) {
    if (!link || !link.href) {
      return false;
    }
    if (link.target && link.target !== "_self") {
      return false;
    }
    if (link.hasAttribute("download") || link.getAttribute("rel") === "external") {
      return false;
    }
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return false;
    }
    if (event.button !== 0) {
      return false;
    }
    var url = new URL(link.href, window.location.href);
    if (url.origin !== window.location.origin) {
      return false;
    }
    if (url.pathname === window.location.pathname && url.search === window.location.search) {
      return false; // same document: an in-page anchor
    }
    return true;
  }

  /** Keep the chrome consistent with the page that was just swapped in. */
  function syncChrome(path) {
    var current = new URL(path, window.location.origin);
    document.querySelectorAll(".site-nav__link").forEach(function (link) {
      var href = new URL(link.href, window.location.href);
      if (href.pathname === current.pathname) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });

    var field = document.getElementById("site-search");
    if (field && current.pathname === "/search/") {
      field.value = current.searchParams.get("q") || "";
    }
  }

  /** Replace the content region and announce the change. */
  function swapContent(html, title) {
    var main = document.getElementById("content");
    if (!main) {
      return false;
    }
    main.innerHTML = html;
    document.title = title;

    var heading = main.querySelector("h1");
    var target = heading || main;
    target.setAttribute("tabindex", "-1");
    target.setAttribute("data-focus-target", "");
    target.focus({ preventScroll: true });

    var announcer = document.querySelector("[data-announcer]");
    if (announcer) {
      announcer.textContent = title;
    }
    return true;
  }

  /** Fetch one URL as a fragment and swap it in. */
  function navigate(url, push) {
    if (window.__djankiDirty) {
      var message =
        window.__djankiDirtyMessage ||
        "You have unsaved changes. Leave this page anyway?";
      if (!window.confirm(message)) {
        return;
      }
      window.__djankiDirty = false;
    }

    var token = ++inFlight;
    fetch(url, {
      headers: { "X-Djanki-Fragment": "1" },
      credentials: "same-origin",
      redirect: "follow",
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        var contentType = response.headers.get("content-type") || "";
        if (contentType.indexOf("text/html") === -1) {
          throw new Error("not HTML");
        }
        if (new URL(response.url || url).origin !== window.location.origin) {
          throw new Error("cross-origin response");
        }
        return response.text().then(function (html) {
          return { html: html, finalUrl: response.url || url, token: token };
        });
      })
      .then(function (result) {
        if (result.token !== inFlight) {
          return;
        }
        var doc = new DOMParser().parseFromString(result.html, "text/html");
        var fragment = doc.querySelector("[data-fragment]");
        if (!fragment) {
          window.location.assign(url);
          return;
        }
        var titleMeta = doc.querySelector('meta[name="djanki-title"]');
        var title = titleMeta ? titleMeta.getAttribute("content") : doc.title;
        if (!swapContent(fragment.innerHTML, title)) {
          window.location.assign(url);
          return;
        }
        if (push) {
          window.history.pushState({ djanki: true }, "", result.finalUrl);
        }
        syncChrome(result.finalUrl);
        initPage();
        window.scrollTo(0, 0);
      })
      .catch(function () {
        window.location.assign(url);
      });
  }

  function initNavigation() {
    if (!window.fetch || !window.history.pushState || !window.DOMParser) {
      return; // an older browser gets ordinary page loads
    }

    window.history.replaceState({ djanki: true }, "", window.location.href);

    document.addEventListener("click", function (event) {
      var link = event.target.closest ? event.target.closest("a[href]") : null;
      if (!isEligible(link, event)) {
        return;
      }
      event.preventDefault();
      navigate(link.href, true);
    });

    window.addEventListener("popstate", function () {
      navigate(window.location.href, false);
    });
  }

  /* ---------------------------------------------------------------------- *
   * Editor: toolbar, preview, shortcuts and unsaved-change guard
   * ---------------------------------------------------------------------- */

  /** Replace one range while keeping the browser's undo stack where possible. */
  function replaceRange(textarea, start, end, replacement) {
    textarea.focus();
    textarea.setSelectionRange(start, end);
    var applied = false;
    try {
      // execCommand("insertText") participates in native undo; setRangeText does
      // not in every browser. The fallback still edits correctly, it just may
      // make the change a separate undo step.
      applied = document.execCommand("insertText", false, replacement);
    } catch (error) {
      applied = false;
    }
    if (!applied) {
      if (typeof textarea.setRangeText === "function") {
        textarea.setRangeText(replacement, start, end, "end");
      } else {
        textarea.value =
          textarea.value.slice(0, start) + replacement + textarea.value.slice(end);
      }
    }
    // Native insertion usually fires input itself; dispatching here keeps the
    // counter, dirty flag and overlay correct in browsers where it does not.
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  }

  /** Replace the selection (or insert a placeholder) and keep focus stable. */
  function wrapSelection(textarea, before, after, placeholder) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var selected = textarea.value.slice(start, end);
    var text = selected || placeholder;
    replaceRange(textarea, start, end, before + text + after);
    if (!selected) {
      var innerStart = start + before.length;
      textarea.setSelectionRange(innerStart, innerStart + placeholder.length);
    }
    textarea.focus();
  }

  /** Prefix every selected line (headings, lists and quotes). */
  function prefixLines(textarea, prefix) {
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var value = textarea.value;
    var lineStart = value.lastIndexOf("\n", start - 1) + 1;
    var lineEnd = value.indexOf("\n", end);
    if (lineEnd === -1) {
      lineEnd = value.length;
    }
    var block = value.slice(lineStart, lineEnd);
    var prefixed = block
      .split("\n")
      .map(function (line) {
        return prefix + line;
      })
      .join("\n");
    replaceRange(textarea, lineStart, lineEnd, prefixed);
    textarea.focus();
  }

  /** Apply one toolbar command to the editor textarea. */
  function applyCommand(textarea, command) {
    switch (command) {
      case "bold":
        wrapSelection(textarea, "**", "**", "bold text");
        break;
      case "italic":
        wrapSelection(textarea, "*", "*", "italic text");
        break;
      case "link":
        wrapSelection(textarea, "[", "](https://)", "link text");
        break;
      case "code":
        wrapSelection(textarea, "`", "`", "code");
        break;
      case "heading":
        prefixLines(textarea, "## ");
        break;
      case "list":
        prefixLines(textarea, "- ");
        break;
      case "quote":
        prefixLines(textarea, "> ");
        break;
      case "template":
        wrapSelection(textarea, "{{", "}}", "Template");
        break;
      default:
        break;
    }
  }

  /* ---------------------------------------------------------------------- *
   * Editor: template insertion with TemplateData
   * ---------------------------------------------------------------------- */

  var TEMPLATE_RECENT_KEY = "djanki.recentTemplates";
  var TEMPLATE_RECENT_LIMIT = 8;
  var TEMPLATE_SUGGEST_DELAY = 250;

  /** Read the remembered template names, tolerating unavailable storage. */
  function readRecentTemplates() {
    try {
      var raw = window.localStorage.getItem(TEMPLATE_RECENT_KEY);
      var parsed = raw ? JSON.parse(raw) : [];
      if (!Array.isArray(parsed)) {
        return [];
      }
      return parsed
        .filter(function (item) {
          return typeof item === "string" && item.trim() !== "";
        })
        .slice(0, TEMPLATE_RECENT_LIMIT);
    } catch (error) {
      return [];
    }
  }

  /** Remember one template name, newest first, without duplicates. */
  function rememberTemplate(name) {
    if (!name) {
      return;
    }
    try {
      var recent = readRecentTemplates().filter(function (item) {
        return item.toLowerCase() !== name.toLowerCase();
      });
      recent.unshift(name);
      window.localStorage.setItem(
        TEMPLATE_RECENT_KEY,
        JSON.stringify(recent.slice(0, TEMPLATE_RECENT_LIMIT))
      );
    } catch (error) {
      /* A private window may refuse storage; insertion still works. */
    }
  }

  /** Drop a leading Template prefix a user may have pasted. */
  function cleanTemplateName(raw) {
    return String(raw || "")
      .trim()
      .replace(/^template\s*:\s*/i, "")
      .trim();
  }

  /** Drop the namespace prefix from an opensearch title such as ``Template:X``. */
  function suggestionName(title) {
    var value = String(title || "").trim();
    var colon = value.indexOf(":");
    if (colon > 0 && value.slice(0, colon).indexOf(" ") === -1) {
      return value.slice(colon + 1).trim();
    }
    return value;
  }

  /** Fetch JSON, resolving to ``null`` for an error status or unavailable fetch. */
  function fetchJsonMaybe(url) {
    if (!window.fetch || !window.Promise) {
      return null;
    }
    return window
      .fetch(url, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
      .then(function (response) {
        if (!response.ok) {
          return null;
        }
        return response.json();
      })
      .catch(function () {
        return null;
      });
  }

  /** Replace the dialog's live status line. */
  function setTemplateStatus(dialog, text) {
    var status = dialog.querySelector("[data-template-status]");
    if (status) {
      status.textContent = text || "";
    }
  }

  /** Remove every generated parameter field. */
  function clearTemplateParams(dialog) {
    var container = dialog.querySelector("[data-template-params]");
    if (container) {
      container.textContent = "";
    }
  }

  /** Render remembered template names as keyboard-reachable chips. */
  function renderRecentTemplates(dialog, nameInput) {
    var wrapper = dialog.querySelector("[data-template-recent]");
    var list = dialog.querySelector("[data-template-recent-list]");
    if (!wrapper || !list) {
      return;
    }
    list.textContent = "";
    var recent = readRecentTemplates();
    wrapper.hidden = recent.length === 0;
    recent.forEach(function (name) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "template-dialog__chip";
      button.setAttribute("data-template-recent-item", name);
      button.textContent = name;
      button.addEventListener("click", function () {
        nameInput.value = name;
        nameInput.focus();
        lookupTemplate(dialog, name);
      });
      list.appendChild(button);
    });
  }

  /** Fill the datalist with Template-namespace titles matching the typed prefix. */
  function updateTemplateSuggestions(dialog, name) {
    var list = dialog.querySelector("[data-template-suggestions]");
    var base = dialog.getAttribute("data-suggest-url");
    if (!list || !base || !name) {
      return;
    }
    var namespace = dialog.getAttribute("data-template-namespace") || "10";
    var url =
      base +
      "?q=" +
      encodeURIComponent(name) +
      "&namespace=" +
      encodeURIComponent(namespace) +
      "&limit=8";
    var request = fetchJsonMaybe(url);
    if (!request) {
      return;
    }
    request.then(function (payload) {
      if (!Array.isArray(payload) || !Array.isArray(payload[1])) {
        return;
      }
      list.textContent = "";
      payload[1].forEach(function (title) {
        var option = document.createElement("option");
        option.value = suggestionName(title);
        list.appendChild(option);
      });
    });
  }

  /** Build one parameter field from a TemplateData parameter object. */
  function buildTemplateParamField(dialog, name, param, index) {
    var field = document.createElement("div");
    field.className = "field template-dialog__param";
    var label = document.createElement("label");
    label.setAttribute("for", "template-dialog-param-" + index);
    label.textContent = param.label || name;
    if (param.required) {
      var required = document.createElement("span");
      required.className = "template-dialog__required";
      required.textContent = " (" + (dialog.getAttribute("data-required-label") || "Required") + ")";
      label.appendChild(required);
    }

    var type = typeof param.type === "string" ? param.type : "unknown";
    var input;
    if (type === "boolean") {
      input = document.createElement("input");
      input.type = "checkbox";
      input.value = "1";
    } else {
      input = document.createElement("input");
      input.type =
        type === "number" ? "number" : type === "date" ? "date" : type === "url" ? "url" : "text";
      input.className = "input";
    }
    input.id = "template-dialog-param-" + index;
    input.setAttribute("data-template-param", name);
    input.setAttribute("data-template-param-type", type);
    if (param.default !== undefined && param.default !== null && param.default !== "") {
      input.placeholder = String(param.default);
    }

    field.appendChild(label);
    field.appendChild(input);

    if (param.description) {
      var description = document.createElement("p");
      description.className = "field__hint";
      description.textContent = String(param.description);
      field.appendChild(description);
    }
    if (Array.isArray(param.aliases) && param.aliases.length > 0) {
      var aliases = document.createElement("p");
      aliases.className = "field__hint";
      aliases.textContent =
        (dialog.getAttribute("data-aliases-label") || "Aliases") + ": " + param.aliases.join(", ");
      field.appendChild(aliases);
    }
    if (param.default !== undefined && param.default !== null && param.default !== "") {
      var fallback = document.createElement("p");
      fallback.className = "field__hint";
      fallback.textContent =
        (dialog.getAttribute("data-default-label") || "Default") + ": " + String(param.default);
      field.appendChild(fallback);
    }
    return field;
  }

  /** Render the ordered TemplateData parameter fields for one template. */
  function renderTemplateParams(dialog, data) {
    clearTemplateParams(dialog);
    var container = dialog.querySelector("[data-template-params]");
    if (!container) {
      return;
    }
    var params = data && data.params && typeof data.params === "object" ? data.params : {};
    var order = data && Array.isArray(data.paramOrder) ? data.paramOrder : [];
    var names = [];
    order.forEach(function (name) {
      if (typeof name === "string" && params[name] && names.indexOf(name) === -1) {
        names.push(name);
      }
    });
    Object.keys(params).forEach(function (name) {
      if (names.indexOf(name) === -1) {
        names.push(name);
      }
    });
    if (names.length === 0) {
      var empty = document.createElement("p");
      empty.className = "field__hint";
      empty.textContent =
        dialog.getAttribute("data-no-params-label") || "No parameters are documented yet.";
      container.appendChild(empty);
      return;
    }
    names.forEach(function (name, index) {
      var param = params[name];
      if (!param || typeof param !== "object") {
        return;
      }
      container.appendChild(buildTemplateParamField(dialog, name, param, index));
    });
  }

  /** Load TemplateData for ``name`` and update the dialog without losing input. */
  function lookupTemplate(dialog, name) {
    updateTemplateSuggestions(dialog, name);
    if (!name) {
      clearTemplateParams(dialog);
      setTemplateStatus(dialog, "");
      return;
    }
    var template = dialog.getAttribute("data-templatedata-url") || "";
    if (template.indexOf("__TITLE__") === -1) {
      return;
    }
    var token = (dialog.__djankiTemplateToken || 0) + 1;
    dialog.__djankiTemplateToken = token;
    setTemplateStatus(dialog, dialog.getAttribute("data-loading-label") || "");
    var request = fetchJsonMaybe(template.replace("__TITLE__", encodeURIComponent(name)));
    if (!request) {
      clearTemplateParams(dialog);
      setTemplateStatus(dialog, dialog.getAttribute("data-no-data-label") || "");
      return;
    }
    request.then(function (payload) {
      if (dialog.__djankiTemplateToken !== token) {
        return;
      }
      var data = payload && payload.templatedata;
      if (!data || typeof data !== "object") {
        clearTemplateParams(dialog);
        setTemplateStatus(dialog, dialog.getAttribute("data-no-data-label") || "");
        return;
      }
      renderTemplateParams(dialog, data);
      setTemplateStatus(dialog, "");
    });
  }

  /** Build the wikitext call from the dialog's current name and parameter values. */
  function buildTemplateCall(dialog, name) {
    var call = "{{" + name;
    dialog.querySelectorAll("[data-template-param]").forEach(function (field) {
      var param = field.getAttribute("data-template-param");
      var value;
      if (field.type === "checkbox") {
        if (!field.checked) {
          return;
        }
        value = field.value || "1";
      } else {
        value = String(field.value || "").trim();
      }
      if (value === "") {
        return;
      }
      // A literal pipe would end the parameter; MediaWiki's {{!}} keeps it inside.
      value = value.replace(/\r?\n/g, " ").replace(/\|/g, "{{!}}");
      call += "|" + param + "=" + value;
    });
    return call + "}}";
  }

  /** Insert the built call at the captured selection and close the dialog. */
  function insertTemplateFromDialog(dialog) {
    var target = dialog.__djankiTarget;
    var nameInput = dialog.querySelector("[data-template-name-input]");
    var name = cleanTemplateName(nameInput ? nameInput.value : "");
    if (!name) {
      if (nameInput) {
        nameInput.focus();
      }
      return;
    }
    if (target && target.textarea) {
      replaceRange(target.textarea, target.start, target.end, buildTemplateCall(dialog, name));
      target.textarea.focus();
    }
    rememberTemplate(name);
    dialog.close();
  }

  /** Wire the dialog once; the same element is reused for later insertions. */
  function wireTemplateDialog(dialog) {
    if (dialog.getAttribute("data-template-wired") === "1") {
      return;
    }
    dialog.setAttribute("data-template-wired", "1");
    var nameInput = dialog.querySelector("[data-template-name-input]");
    var cancel = dialog.querySelector("[data-template-cancel]");
    var insert = dialog.querySelector("[data-template-insert]");
    if (nameInput) {
      nameInput.addEventListener("input", function () {
        window.clearTimeout(dialog.__djankiSuggestTimer);
        dialog.__djankiSuggestTimer = window.setTimeout(function () {
          lookupTemplate(dialog, cleanTemplateName(nameInput.value));
        }, TEMPLATE_SUGGEST_DELAY);
      });
      nameInput.addEventListener("change", function () {
        lookupTemplate(dialog, cleanTemplateName(nameInput.value));
      });
    }
    if (cancel) {
      cancel.addEventListener("click", function () {
        dialog.close();
      });
    }
    if (insert) {
      insert.addEventListener("click", function () {
        insertTemplateFromDialog(dialog);
      });
    }
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) {
        dialog.close();
      }
    });
  }

  /** Open the template dialog, or fall back to the plain ``{{Template}}`` insert. */
  function openTemplateDialog(form, textarea) {
    var scope = form.parentNode || document;
    var dialog = scope.querySelector("[data-template-dialog]");
    if (!dialog || typeof dialog.showModal !== "function") {
      wrapSelection(textarea, "{{", "}}", "Template");
      return;
    }
    var start = textarea.selectionStart;
    var end = textarea.selectionEnd;
    var selected = textarea.value.slice(start, end).trim();
    dialog.__djankiTarget = { textarea: textarea, start: start, end: end };
    wireTemplateDialog(dialog);
    var nameInput = dialog.querySelector("[data-template-name-input]");
    if (nameInput) {
      nameInput.value = selected && selected.indexOf("{") === -1 ? cleanTemplateName(selected) : "";
      renderRecentTemplates(dialog, nameInput);
    }
    clearTemplateParams(dialog);
    setTemplateStatus(dialog, "");
    try {
      if (!dialog.open) {
        dialog.showModal();
      }
    } catch (error) {
      wrapSelection(textarea, "{{", "}}", "Template");
      return;
    }
    if (nameInput) {
      nameInput.focus();
      nameInput.select();
      if (nameInput.value) {
        lookupTemplate(dialog, cleanTemplateName(nameInput.value));
      }
    }
  }

  /* ---------------------------------------------------------------------- *
   * Editor: client-side syntax highlighting and find/replace
   * ---------------------------------------------------------------------- */

  var HTML_ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  };

  var INLINE_TOKEN_RE =
    /<!--[\s\S]*?-->|\{\{[^{}\n]*\}\}|!?\[[^\]\n]*\]\([^)\n]*\)|\[\[[^\]\n]*\]\]|\[https?:\/\/[^\]\n]+\]|'''[^'\n]+'''|''[^'\n]+''|\*\*[^*\n]+\*\*|\*[^*\n]+\*|`[^`\n]+`|<\/?[A-Za-z][^>\n]*>/g;

  /** Escape source text before it is placed in generated overlay HTML. */
  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (character) {
      return HTML_ESCAPES[character];
    });
  }

  /** Wrap one already-escaped token in its highlight class. */
  function highlightSpan(kind, text) {
    return '<span class="' + kind + '">' + escapeHtml(text) + "</span>";
  }

  /** Classify one inline token and return its escaped, wrapped markup. */
  function highlightToken(token) {
    if (token.slice(0, 4) === "<!--") {
      return highlightSpan("tok-comment", token);
    }
    if (token.slice(0, 2) === "{{") {
      return highlightSpan("tok-template", token);
    }
    if (token.slice(0, 2) === "[[") {
      return highlightSpan("tok-link", token);
    }
    if (token.slice(0, 1) === "!" || token.slice(0, 1) === "[") {
      return highlightSpan("tok-link", token);
    }
    if (token.slice(0, 3) === "'''") {
      return highlightSpan("tok-bold", token);
    }
    if (token.slice(0, 2) === "''") {
      return highlightSpan("tok-italic", token);
    }
    if (token.slice(0, 2) === "**") {
      return highlightSpan("tok-bold", token);
    }
    if (token.slice(0, 1) === "*") {
      return highlightSpan("tok-italic", token);
    }
    if (token.slice(0, 1) === "`") {
      return highlightSpan("tok-code", token);
    }
    if (token.slice(0, 1) === "<") {
      return highlightSpan("tok-tag", token);
    }
    return escapeHtml(token);
  }

  /** Highlight inline tokens in one line, escaping all unmatched text. */
  function highlightInline(text) {
    var output = "";
    var cursor = 0;
    var match;
    INLINE_TOKEN_RE.lastIndex = 0;
    while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
      output += escapeHtml(text.slice(cursor, match.index));
      output += highlightToken(match[0]);
      cursor = match.index + match[0].length;
    }
    output += escapeHtml(text.slice(cursor));
    return output;
  }

  /** Highlight one line, carrying fenced-code and comment state across lines. */
  function highlightLine(line, state) {
    if (state.comment) {
      var commentEnd = line.indexOf("-->");
      if (commentEnd === -1) {
        return highlightSpan("tok-comment", line);
      }
      state.comment = false;
      return (
        highlightSpan("tok-comment", line.slice(0, commentEnd + 3)) +
        highlightLine(line.slice(commentEnd + 3), state)
      );
    }

    var fence = /^\s*```/.test(line);
    if (state.fence) {
      if (fence) {
        state.fence = false;
      }
      return highlightSpan("tok-code", line);
    }
    if (fence) {
      state.fence = true;
      return highlightSpan("tok-code", line);
    }

    var openComment = line.indexOf("<!--");
    if (openComment !== -1 && line.indexOf("-->", openComment + 4) === -1) {
      state.comment = true;
      return (
        highlightInline(line.slice(0, openComment)) +
        highlightSpan("tok-comment", line.slice(openComment))
      );
    }

    if (/^#{1,6}\s+/.test(line)) {
      return highlightSpan("tok-heading", line);
    }
    var wikiHeading = line.match(/^(={1,6})(.*?)(={1,6})\s*$/);
    if (
      wikiHeading !== null &&
      wikiHeading[1].length === wikiHeading[3].length &&
      wikiHeading[2].trim() !== ""
    ) {
      return highlightSpan("tok-heading", line);
    }
    var list = line.match(/^(\s*)([*#:;+>-]+)(\s+)([\s\S]*)$/);
    if (list !== null) {
      return (
        escapeHtml(list[1]) +
        highlightSpan("tok-list", list[2]) +
        escapeHtml(list[3]) +
        highlightInline(list[4])
      );
    }
    var table = line.match(/^(\s*)(\{\||\|\}|\|\+|\|-|\||!)([\s\S]*)$/);
    if (table !== null) {
      return (
        escapeHtml(table[1]) +
        highlightSpan("tok-punct", table[2]) +
        highlightInline(table[3])
      );
    }
    return highlightInline(line);
  }

  /** Build and maintain the highlight overlay behind one editor textarea. */
  function initHighlighter(form, input) {
    var surface = form.querySelector(".editor-surface");
    var highlight = form.querySelector("[data-editor-highlight]");
    if (!surface || !highlight) {
      return null;
    }
    var code = highlight.querySelector("code") || highlight;
    var state = { fence: false, comment: false };
    var frame = 0;

    var render = function () {
      state.fence = false;
      state.comment = false;
      var lines = input.value.split("\n");
      var output = [];
      for (var index = 0; index < lines.length; index += 1) {
        output.push(highlightLine(lines[index], state));
      }
      // The trailing newline keeps the overlay's last line aligned with the
      // textarea's own trailing empty line.
      code.innerHTML = output.join("\n") + "\n";
    };

    var measure = function () {
      if (!input.clientWidth || !input.clientHeight) {
        return;
      }
      highlight.style.width = input.clientWidth + "px";
      highlight.style.height = input.clientHeight + "px";
      highlight.scrollTop = input.scrollTop;
      highlight.scrollLeft = input.scrollLeft;
    };

    var syncScroll = function () {
      highlight.scrollTop = input.scrollTop;
      highlight.scrollLeft = input.scrollLeft;
    };

    var schedule = function () {
      if (frame) {
        return;
      }
      var request = window.requestAnimationFrame || function (callback) {
        return window.setTimeout(callback, 16);
      };
      frame = request(function () {
        frame = 0;
        render();
        // The appearance or disappearance of a scrollbar changes the content
        // width, so re-measure on every content update.
        measure();
      });
    };

    highlight.setAttribute(
      "data-language",
      surface.getAttribute("data-editor-language") || "markdown"
    );
    render();
    measure();
    // Add the transparency switch only after the overlay has content, so a
    // failure earlier in this function leaves ordinary visible text.
    surface.classList.add("has-highlight");
    input.addEventListener("input", schedule);
    input.addEventListener("scroll", syncScroll);
    // An IME's uncommitted text is not always reflected in textarea.value, so
    // hide the overlay while composing and let the textarea show its own text.
    input.addEventListener("compositionstart", function () {
      surface.classList.remove("has-highlight");
    });
    input.addEventListener("compositionend", function () {
      surface.classList.add("has-highlight");
      schedule();
    });
    window.addEventListener("resize", measure);
    if (window.ResizeObserver) {
      new ResizeObserver(measure).observe(input);
    }
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(measure);
    }
    return { measure: measure, syncScroll: syncScroll };
  }

  /** Escape a string for use inside a regular expression. */
  function escapeRegExp(text) {
    return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  /** Return every case-insensitive match of ``query`` with original offsets. */
  function findMatches(value, query) {
    var matches = [];
    if (!query) {
      return matches;
    }
    var pattern = new RegExp(escapeRegExp(query), "gi");
    var match;
    while ((match = pattern.exec(value)) !== null) {
      matches.push({ start: match.index, end: match.index + match[0].length });
      if (match[0].length === 0) {
        pattern.lastIndex += 1;
      }
    }
    return matches;
  }

  /** Wire the find/replace panel and its keyboard shortcuts for one editor. */
  function initFind(form, input, highlighter) {
    var panel = form.querySelector("[data-editor-find]");
    var openButton = form.querySelector("[data-editor-find-open]");
    var queryInput = form.querySelector("[data-find-query]");
    var replacementInput = form.querySelector("[data-find-replacement]");
    var status = form.querySelector("[data-find-status]");
    if (!panel || !queryInput || !replacementInput) {
      return null;
    }
    var noMatches = panel.getAttribute("data-no-matches") || "No matches";
    var replacedAll = panel.getAttribute("data-replaced-all") || "Replaced all";

    var setStatus = function (message) {
      if (status) {
        status.textContent = message || "";
      }
    };

    var focusEditor = function () {
      input.focus();
      if (highlighter) {
        highlighter.syncScroll();
      }
    };

    var open = function () {
      panel.hidden = false;
      if (openButton) {
        openButton.setAttribute("aria-expanded", "true");
      }
      queryInput.focus();
      queryInput.select();
    };

    var close = function () {
      panel.hidden = true;
      if (openButton) {
        openButton.setAttribute("aria-expanded", "false");
      }
      setStatus("");
      focusEditor();
    };

    var selectMatch = function (matches, chosen) {
      input.focus();
      input.setSelectionRange(matches[chosen].start, matches[chosen].end);
      if (highlighter) {
        highlighter.syncScroll();
      }
      setStatus(chosen + 1 + " / " + matches.length);
    };

    var move = function (backwards) {
      var query = queryInput.value;
      var matches = findMatches(input.value, query);
      if (matches.length === 0) {
        setStatus(query ? noMatches : "");
        return;
      }
      var boundary = backwards ? input.selectionStart : input.selectionEnd;
      var chosen = -1;
      if (backwards) {
        for (var index = matches.length - 1; index >= 0; index -= 1) {
          if (matches[index].end <= boundary) {
            chosen = index;
            break;
          }
        }
        if (chosen === -1) {
          chosen = matches.length - 1;
        }
      } else {
        for (var next = 0; next < matches.length; next += 1) {
          if (matches[next].start >= boundary) {
            chosen = next;
            break;
          }
        }
        if (chosen === -1) {
          chosen = 0;
        }
      }
      selectMatch(matches, chosen);
    };

    var replaceCurrent = function () {
      var query = queryInput.value;
      if (!query) {
        return;
      }
      var selected = input.value.slice(input.selectionStart, input.selectionEnd);
      if (selected.toLowerCase() === query.toLowerCase()) {
        replaceRange(
          input,
          input.selectionStart,
          input.selectionEnd,
          replacementInput.value
        );
      }
      move(false);
    };

    var replaceAll = function () {
      var query = queryInput.value;
      if (!query) {
        return;
      }
      var pattern = new RegExp(escapeRegExp(query), "gi");
      var replacement = replacementInput.value;
      var result = input.value.replace(pattern, function () {
        return replacement;
      });
      if (result === input.value) {
        setStatus(noMatches);
        return;
      }
      replaceRange(input, 0, input.value.length, result);
      setStatus(replacedAll);
    };

    if (openButton) {
      openButton.addEventListener("click", open);
    }
    var bind = function (selector, handler) {
      var node = panel.querySelector(selector);
      if (node) {
        node.addEventListener("click", handler);
      }
    };
    bind("[data-find-close]", close);
    bind("[data-find-next]", function () {
      move(false);
    });
    bind("[data-find-prev]", function () {
      move(true);
    });
    bind("[data-find-replace]", replaceCurrent);
    bind("[data-find-replace-all]", replaceAll);

    queryInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter") {
        event.preventDefault();
        move(event.shiftKey);
      } else if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });
    replacementInput.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });

    return {
      open: open,
      close: close,
      isOpen: function () {
        return !panel.hidden;
      },
      contains: function (node) {
        return panel.contains(node);
      },
    };
  }

  /** Switch the editor between writing and a server-rendered preview. */
  function showPreview(form, surface, preview, mode) {
    surface.setAttribute("data-mode", mode);
    form.querySelectorAll("[data-editor-mode]").forEach(function (button) {
      button.setAttribute(
        "aria-pressed",
        button.getAttribute("data-editor-mode") === mode ? "true" : "false"
      );
    });
    if (mode !== "preview") {
      return;
    }

    var input = form.querySelector("[data-editor-input]");
    var token = form.querySelector('input[name="csrfmiddlewaretoken"]');
    var url = form.getAttribute("data-preview-url");
    if (!input || !url) {
      return;
    }
    preview.setAttribute("aria-busy", "true");
    preview.innerHTML = "";
    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRFToken": token ? token.value : "",
      },
      body: new URLSearchParams({ main: input.value }),
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        preview.innerHTML = data.html || "";
        initMediaViewer(preview, data.media || {});
      })
      .catch(function () {
        preview.innerHTML = "";
        var notice = document.createElement("p");
        notice.className = "muted";
        notice.textContent =
          preview.getAttribute("data-error") || "The preview could not be loaded.";
        preview.appendChild(notice);
      })
      .then(function () {
        preview.removeAttribute("aria-busy");
      });
  }

  /** Wire one editor form, if present. */
  function initEditor() {
    document.querySelectorAll("[data-editor-form]").forEach(function (form) {
      var input = form.querySelector("[data-editor-input]");
      if (!input) {
        return;
      }
      var surface = form.querySelector(".editor-surface");
      var preview = form.querySelector("[data-editor-preview]");
      var counter = form.querySelector("[data-editor-count]");
      var initial = input.value;
      var dirty = false;
      var highlighter = initHighlighter(form, input);
      var findPanel = initFind(form, input, highlighter);

      var updateCount = function () {
        if (counter) {
          counter.textContent = String(input.value.length);
        }
      };
      var updateDirty = function () {
        dirty = input.value !== initial;
        window.__djankiDirty = dirty;
        if (dirty && form.dataset.dirtyMessage) {
          window.__djankiDirtyMessage = form.dataset.dirtyMessage;
        }
      };

      form.querySelectorAll("[data-md]").forEach(function (button) {
        button.addEventListener("click", function () {
          var command = button.getAttribute("data-md");
          if (command === "template") {
            openTemplateDialog(form, input);
          } else {
            applyCommand(input, command);
          }
        });
      });

      form.querySelectorAll("[data-editor-mode]").forEach(function (button) {
        button.addEventListener("click", function () {
          if (!surface || !preview) {
            return;
          }
          var mode = button.getAttribute("data-editor-mode");
          if (mode === "preview" && findPanel && findPanel.isOpen()) {
            findPanel.close();
          }
          showPreview(form, surface, preview, mode);
          if (mode !== "preview" && highlighter) {
            highlighter.measure();
            highlighter.syncScroll();
          }
        });
      });

      input.addEventListener("input", function () {
        updateCount();
        updateDirty();
      });

      updateCount();
      updateDirty();

      form.addEventListener("submit", function () {
        window.__djankiDirty = false;
      });

      form.addEventListener("keydown", function (event) {
        if (
          findPanel &&
          (event.metaKey || event.ctrlKey) &&
          !event.altKey &&
          event.key.toLowerCase() === "f" &&
          (document.activeElement === input || findPanel.contains(document.activeElement))
        ) {
          event.preventDefault();
          findPanel.open();
          return;
        }
        if (findPanel && event.key === "Escape" && findPanel.isOpen()) {
          event.preventDefault();
          findPanel.close();
          return;
        }
        if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
          event.preventDefault();
          if (typeof form.requestSubmit === "function") {
            form.requestSubmit();
          } else {
            form.submit();
          }
        }
      });

      window.addEventListener("beforeunload", function (event) {
        if (!dirty || !input.isConnected) {
          return;
        }
        event.preventDefault();
        event.returnValue = "";
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Media viewer
   * ---------------------------------------------------------------------- */

  var mediaViewer = null;
  var mediaTrigger = null;

  /** Return the page's inline-URL to file-metadata map, or an empty object. */
  function mediaMap() {
    var script = document.getElementById("djanki-media-map");
    if (!script) {
      return {};
    }
    try {
      return JSON.parse(script.textContent || "{}");
    } catch (error) {
      return {};
    }
  }

  /** Look up viewer metadata for an image's source URL. */
  function mediaEntry(map, image) {
    var source = image.getAttribute("src") || "";
    if (map[source]) {
      return map[source];
    }
    try {
      var path = new URL(source, window.location.href).pathname;
      return map[path] || null;
    } catch (error) {
      return null;
    }
  }

  /** Close the lightbox and return focus to the control that opened it. */
  function closeMediaViewer() {
    if (!mediaViewer) {
      return;
    }
    if (typeof mediaViewer.close === "function" && mediaViewer.open) {
      mediaViewer.close();
      return;
    }
    mediaViewer.removeAttribute("open");
    if (mediaTrigger && mediaTrigger.isConnected) {
      mediaTrigger.focus();
    }
  }

  /** Open the shared lightbox for one rendered image. */
  function openMediaViewer(image, entry, caption, trigger) {
    if (!mediaViewer) {
      mediaViewer = document.querySelector("[data-media-viewer]");
    }
    if (!mediaViewer) {
      return;
    }
    mediaTrigger = trigger || image;
    var picture = mediaViewer.querySelector("[data-media-image]");
    var captionNode = mediaViewer.querySelector("[data-media-caption]");
    var fileLink = mediaViewer.querySelector("[data-media-file-link]");
    var downloadLink = mediaViewer.querySelector("[data-media-download]");

    if (picture) {
      picture.src = image.currentSrc || image.src;
      picture.alt = caption || image.getAttribute("alt") || "";
    }
    if (captionNode) {
      captionNode.textContent = caption || "";
    }
    if (caption) {
      mediaViewer.setAttribute("aria-labelledby", "djanki-media-caption");
      mediaViewer.removeAttribute("aria-label");
    } else {
      mediaViewer.removeAttribute("aria-labelledby");
      mediaViewer.setAttribute("aria-label", mediaViewer.getAttribute("data-title") || "Image");
    }
    if (fileLink) {
      if (entry && entry.page) {
        fileLink.href = entry.page;
        fileLink.hidden = false;
      } else {
        fileLink.hidden = true;
      }
    }
    if (downloadLink) {
      if (entry && entry.download) {
        downloadLink.href = entry.download;
        downloadLink.hidden = false;
      } else {
        downloadLink.hidden = true;
      }
    }

    if (typeof mediaViewer.showModal === "function") {
      if (!mediaViewer.open) {
        mediaViewer.showModal();
      }
    } else {
      mediaViewer.setAttribute("open", "");
      var focusables = mediaViewer.querySelectorAll(
        'button:not([hidden]), a[href]:not([hidden]), [tabindex]:not([tabindex="-1"])'
      );
      if (focusables.length) {
        focusables[0].focus();
      }
    }
    var closeButton = mediaViewer.querySelector("[data-media-close]");
    if (closeButton) {
      closeButton.focus();
    }
  }

  /** Add a view affordance to each rendered content image in ``scope``. */
  function enhanceMedia(scope, map) {
    var images = scope.querySelectorAll(".prose img, [data-page-body] img, .editor-preview img");
    images.forEach(function (image) {
      if (image.hasAttribute("data-media-ready")) {
        return;
      }
      image.setAttribute("data-media-ready", "");

      var entry = mediaEntry(map, image);
      var alt = image.getAttribute("alt") || (entry && entry.name) || "";
      var caption = alt;
      var figure = image.closest("figure");
      var figcaption = figure ? figure.querySelector("figcaption") : null;
      if (figcaption && figcaption.textContent.trim()) {
        caption = figcaption.textContent.trim();
      }

      var link = image.closest("a");
      var container = document.createElement("span");
      container.className = "media-thumb";
      if (link) {
        // Keep the link intact: the image still navigates, and the view button
        // sits beside the link rather than nested inside it.
        link.parentNode.insertBefore(container, link);
        container.appendChild(link);
      } else {
        image.parentNode.insertBefore(container, image);
        container.appendChild(image);
      }

      var trigger = document.createElement("button");
      trigger.type = "button";
      trigger.className = "media-thumb__view";
      trigger.setAttribute("data-media-open", "");
      var viewLabel = (mediaViewer && mediaViewer.getAttribute("data-view-label")) || "View image";
      trigger.setAttribute("aria-label", alt ? viewLabel + ": " + alt : viewLabel);
      trigger.title = viewLabel;
      trigger.innerHTML =
        '<svg class="icon icon--small" aria-hidden="true" focusable="false"><use href="#i-eye"></use></svg>';
      trigger.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        openMediaViewer(image, entry, caption, trigger);
      });
      container.appendChild(trigger);

      if (!link) {
        // The button carries the keyboard action; the image itself is a
        // pointer shortcut, so it does not become a second tab stop.
        image.classList.add("media-thumb__image");
        image.addEventListener("click", function (event) {
          event.preventDefault();
          openMediaViewer(image, entry, caption, trigger);
        });
      }
    });
  }

  /** Initialise the lightbox and enhance the images in ``scope`` (and descendants). */
  function initMediaViewer(scope, map) {
    mediaViewer = mediaViewer || document.querySelector("[data-media-viewer]");
    if (mediaViewer && !mediaViewer.hasAttribute("data-media-wired")) {
      mediaViewer.setAttribute("data-media-wired", "");
      var closeButton = mediaViewer.querySelector("[data-media-close]");
      if (closeButton) {
        closeButton.addEventListener("click", closeMediaViewer);
      }
      mediaViewer.addEventListener("click", function (event) {
        if (event.target === mediaViewer) {
          closeMediaViewer();
          return;
        }
        if (event.target.closest && event.target.closest("a[href]")) {
          closeMediaViewer();
        }
      });
      mediaViewer.addEventListener("cancel", function (event) {
        event.preventDefault();
        closeMediaViewer();
      });
      mediaViewer.addEventListener("close", function () {
        if (mediaTrigger && mediaTrigger.isConnected) {
          mediaTrigger.focus();
        }
      });
      mediaViewer.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          event.preventDefault();
          closeMediaViewer();
          return;
        }
        // Browsers without dialog.showModal() get the same Tab containment by
        // hand; native modal dialogs already trap focus.
        if (event.key !== "Tab" || typeof mediaViewer.showModal === "function") {
          return;
        }
        var focusables = mediaViewer.querySelectorAll(
          'button:not([hidden]), a[href]:not([hidden]), [tabindex]:not([tabindex="-1"])'
        );
        if (!focusables.length) {
          return;
        }
        var first = focusables[0];
        var last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      });
    }
    enhanceMedia(scope || document, map || mediaMap());
  }

  /* ---------------------------------------------------------------------- *
   * Property editor rows
   * ---------------------------------------------------------------------- */

  /** Append one blank category, alias or infobox row to the property editor. */
  function initPropertyRows() {
    document.querySelectorAll("[data-add-property-row]").forEach(function (button) {
      button.addEventListener("click", function () {
        var kind = button.getAttribute("data-add-property-row");
        var container = document.querySelector('[data-property-rows="' + kind + '"]');
        var template = document.querySelector(
          'template[data-property-template="' + kind + '"]'
        );
        if (!container || !template || !template.content.firstElementChild) {
          return;
        }
        var field = kind === "infobox" ? "infobox_key" : kind;
        // Multi-field rows (TemplateData) have no input named after the kind, so
        // fall back to the current row count.
        var index =
          container.querySelectorAll('[name="' + field + '"]').length ||
          container.querySelectorAll(".property-row").length;
        var row = template.content.firstElementChild.cloneNode(true);
        row.querySelectorAll('input[type="checkbox"]').forEach(function (box) {
          box.value = String(index);
        });
        container.appendChild(row);
        var input = row.querySelector("input");
        if (input) {
          input.focus();
        }
      });
    });
  }

  /** Turn a row's "Remove" control into a toggle for its hidden checkbox. */
  function initRemoveRows() {
    document.querySelectorAll("[data-remove-row]").forEach(function (button) {
      var initialBox = button.closest(".property-row")
        ? button.closest(".property-row").querySelector('input[type="checkbox"]')
        : null;
      button.setAttribute("aria-pressed", initialBox && initialBox.checked ? "true" : "false");
      button.addEventListener("click", function () {
        var row = button.closest(".property-row");
        if (!row) {
          return;
        }
        var box = row.querySelector('input[type="checkbox"]');
        if (!box) {
          return;
        }
        box.checked = !box.checked;
        row.classList.toggle("is-removed", box.checked);
        button.setAttribute("aria-pressed", box.checked ? "true" : "false");
        var label = box.checked
          ? button.getAttribute("data-undo-label")
          : button.getAttribute("data-remove-label");
        if (label) {
          button.textContent = label;
        }
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Upload drop zone
   * ---------------------------------------------------------------------- */

  /** Show the chosen file and accept a drop on the label. */
  function initDropzones() {
    document.querySelectorAll("[data-dropzone]").forEach(function (zone) {
      var input = zone.querySelector('input[type="file"]');
      var label = zone.querySelector("[data-file-name]");
      if (!input) {
        return;
      }

      var show = function () {
        if (label) {
          label.textContent = input.files && input.files.length ? input.files[0].name : "";
        }
      };

      input.addEventListener("change", show);
      ["dragenter", "dragover"].forEach(function (name) {
        zone.addEventListener(name, function (event) {
          event.preventDefault();
          zone.classList.add("is-dragging");
        });
      });
      ["dragleave", "drop"].forEach(function (name) {
        zone.addEventListener(name, function (event) {
          event.preventDefault();
          zone.classList.remove("is-dragging");
        });
      });
      zone.addEventListener("drop", function (event) {
        if (!event.dataTransfer || !event.dataTransfer.files.length) {
          return;
        }
        try {
          input.files = event.dataTransfer.files;
        } catch (error) {
          return;
        }
        show();
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
  }

  /* ---------------------------------------------------------------------- *
   * Recent changes: live updates
   * ---------------------------------------------------------------------- */

  var RC_POLL_MS = 30000;
  var liveStates = [];
  var liveVisibilityBound = false;

  /** Stop one live poller's interval. */
  function stopLivePolling(state) {
    if (state.timer !== null) {
      window.clearInterval(state.timer);
      state.timer = null;
    }
    state.busy = false;
  }

  /** Show the "new changes" notice above the stream. */
  function showLiveNotice(state, count) {
    if (!state.notice) {
      return;
    }
    state.notice.hidden = false;
    if (state.noticeText) {
      state.noticeText.textContent = state.message + " (" + count + ")";
    }
    if (state.status) {
      state.status.textContent = state.message;
    }
  }

  /** Hide the notice, for example when the reader turns live updates off. */
  function hideLiveNotice(state) {
    if (state.notice) {
      state.notice.hidden = true;
    }
  }

  /** Build the updates URL from the current filters plus the last seen time. */
  function liveUpdatesUrl(state) {
    var url = new URL(state.endpoint, window.location.href);
    var params = new URLSearchParams(window.location.search);
    params.delete("page");
    params.delete("group");
    params.delete("since");
    params.delete("live");
    if (state.since) {
      params.set("since", state.since);
    }
    params.forEach(function (value, key) {
      url.searchParams.set(key, value);
    });
    return url.toString();
  }

  /** Poll once for rows newer than the last seen timestamp. */
  function pollLiveUpdates(state) {
    if (document.hidden || state.busy || !state.root.isConnected) {
      return;
    }
    state.busy = true;
    fetch(liveUpdatesUrl(state), {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        if (data && data.latest) {
          state.since = data.latest;
        }
        var count = data && data.rows ? data.rows.length : 0;
        if (count > 0) {
          showLiveNotice(state, count);
        }
      })
      .catch(function () {
        stopLivePolling(state);
        if (state.status) {
          state.status.textContent = "";
        }
      })
      .then(function () {
        state.busy = false;
      });
  }

  /** Start polling until the tab is hidden or the reader turns it off. */
  function startLivePolling(state) {
    stopLivePolling(state);
    if (document.hidden || !state.root.isConnected) {
      return;
    }
    hideLiveNotice(state);
    pollLiveUpdates(state);
    state.timer = window.setInterval(function () {
      pollLiveUpdates(state);
    }, RC_POLL_MS);
  }

  /** Wire every recent-changes page that offers the live toggle. */
  function initRecentChangesLive() {
    liveStates = liveStates.filter(function (state) {
      return state.root.isConnected;
    });
    document.querySelectorAll("[data-rc-live-root]").forEach(function (root) {
      if (root.getAttribute("data-rc-live-bound") === "1") {
        return;
      }
      var toggle = root.querySelector("[data-rc-live]");
      var endpoint = root.getAttribute("data-rc-updates-url");
      if (!toggle || !endpoint) {
        return;
      }
      root.setAttribute("data-rc-live-bound", "1");
      var state = {
        root: root,
        toggle: toggle,
        endpoint: endpoint,
        since: root.getAttribute("data-rc-since") || "",
        message: root.getAttribute("data-rc-message-new") || "New changes are available.",
        notice: root.querySelector("[data-rc-live-notice]"),
        noticeText: root.querySelector("[data-rc-live-notice-text]"),
        status: root.querySelector("[data-rc-live-status]"),
        timer: null,
        busy: false,
      };
      var refresh = root.querySelector("[data-rc-live-refresh]");
      if (refresh) {
        refresh.addEventListener("click", function () {
          window.location.reload();
        });
      }
      toggle.addEventListener("change", function () {
        if (toggle.checked) {
          startLivePolling(state);
        } else {
          stopLivePolling(state);
          hideLiveNotice(state);
        }
      });
      liveStates.push(state);
      if (toggle.checked) {
        startLivePolling(state);
      }
    });

    if (!liveVisibilityBound) {
      document.addEventListener("visibilitychange", function () {
        liveStates = liveStates.filter(function (state) {
          return state.root.isConnected;
        });
        liveStates.forEach(function (state) {
          if (document.hidden) {
            stopLivePolling(state);
          } else if (state.toggle.checked) {
            startLivePolling(state);
          }
        });
      });
      liveVisibilityBound = true;
    }
  }


  /* ---------------------------------------------------------------------- *
   * Header search suggestions
   * ---------------------------------------------------------------------- */

  /**
   * Title suggestions under the header search box, from the existing
   * OpenSearch endpoint. The form still submits normally; this only offers
   * a shortcut to a page whose title already matches.
   */
  function initSearchSuggest() {
    var input = document.getElementById("site-search");
    if (!input || !window.fetch) {
      return;
    }
    var form = input.closest("form");
    if (!form) {
      return;
    }
    var list = document.createElement("ul");
    list.className = "search-suggest";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    form.appendChild(list);
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-autocomplete", "list");

    var timer = null;
    var sequence = 0;
    var activeIndex = -1;

    function close() {
      list.hidden = true;
      list.textContent = "";
      activeIndex = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function render(titles, urls) {
      list.textContent = "";
      activeIndex = -1;
      if (!titles.length) {
        close();
        return;
      }
      titles.forEach(function (title, index) {
        var item = document.createElement("li");
        var link = document.createElement("a");
        link.className = "search-suggest__item";
        link.id = "search-suggest-" + index;
        link.setAttribute("role", "option");
        link.setAttribute("aria-selected", "false");
        link.href = urls[index] || "#";
        link.textContent = title;
        item.appendChild(link);
        list.appendChild(item);
      });
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function query() {
      var value = input.value.trim();
      if (!value) {
        close();
        return;
      }
      var ticket = ++sequence;
      fetch("/api/v1/search/opensearch/?q=" + encodeURIComponent(value), {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      })
        .then(function (response) {
          return response.ok ? response.json() : null;
        })
        .then(function (data) {
          if (ticket !== sequence || !Array.isArray(data)) {
            return;
          }
          render(data[1] || [], data[3] || []);
        })
        .catch(function () {
          /* Suggestions are an enhancement; the form works without them. */
        });
    }

    input.addEventListener("input", function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(query, 160);
    });
    input.addEventListener("keydown", function (event) {
      var items = list.querySelectorAll(".search-suggest__item");
      if (list.hidden || !items.length) {
        return;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        activeIndex =
          event.key === "ArrowDown"
            ? Math.min(activeIndex + 1, items.length - 1)
            : Math.max(activeIndex - 1, -1);
        items.forEach(function (item, index) {
          item.setAttribute("aria-selected", index === activeIndex ? "true" : "false");
        });
        if (activeIndex >= 0) {
          input.setAttribute("aria-activedescendant", items[activeIndex].id);
        } else {
          input.removeAttribute("aria-activedescendant");
        }
      } else if (event.key === "Enter" && activeIndex >= 0) {
        event.preventDefault();
        window.location.assign(items[activeIndex].href);
      } else if (event.key === "Escape") {
        close();
      }
    });
    document.addEventListener("click", function (event) {
      if (!form.contains(event.target)) {
        close();
      }
    });
    input.addEventListener("blur", function () {
      window.setTimeout(close, 120);
    });
  }

  /* ---------------------------------------------------------------------- *
   * Boot
   * ---------------------------------------------------------------------- */

  /** Enhance elements inside the content region; safe to run after a swap. */
  function initPage() {
    initOutline();
    initEditor();
    initMediaViewer(document);
    initPropertyRows();
    initDropzones();
    initRecentChangesLive();
  }

  /** One-time shell features. */
  function init() {
    initTheme();
    initDisclosures();
    initSearchShortcut();
    initSearchSuggest();
    initRemoveRows();
    initNavigation();
    initPage();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
