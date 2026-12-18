(function () {
  "use strict";

  var SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !SDK.React || !window.__HERMES_PLUGINS__) return;

  var React = SDK.React;
  var h = React.createElement;
  var useState = SDK.hooks.useState;
  var useEffect = SDK.hooks.useEffect;
  var useCallback = SDK.hooks.useCallback;
  var C = SDK.components || {};
  var Card = C.Card || "div";
  var CardHeader = C.CardHeader || "div";
  var CardTitle = C.CardTitle || "h3";
  var CardContent = C.CardContent || "div";
  var Badge = C.Badge || "span";
  var Button = C.Button || "button";
  var Input = C.Input || "input";
  var Label = C.Label || "label";

  var API = "/api/plugins/tiiny-integration";

  function postJSON(path, body) {
    return SDK.fetchJSON(API + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  }

  function numOrNull(v) {
    if (v === "" || v === null || v === undefined) return null;
    var n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function intOrNull(v) {
    if (v === "" || v === null || v === undefined) return null;
    var n = parseInt(v, 10);
    return Number.isFinite(n) ? n : null;
  }

  function TiinyLabPage() {
    var _s = useState(null), status = _s[0], setStatus = _s[1];
    var _m = useState([]), models = _m[0], setModels = _m[1];
    var _f = useState("text"), filter = _f[0], setFilter = _f[1];
    var _l = useState(true), loading = _l[0], setLoading = _l[1];
    var _e = useState(null), error = _e[0], setError = _e[1];
    var _n = useState(null), notice = _n[0], setNotice = _n[1];
    var _ed = useState(null), editing = _ed[0], setEditing = _ed[1];
    var _fm = useState({}), form = _fm[0], setForm = _fm[1];
    var _busy = useState(false), busy = _busy[0], setBusy = _busy[1];
    var _cl = useState("95"), chatLimitInput = _cl[0], setChatLimitInput = _cl[1];
    var _il = useState("85"), imageLimitInput = _il[0], setImageLimitInput = _il[1];
    var _ito = useState("1500"), imageTimeoutInput = _ito[0], setImageTimeoutInput = _ito[1];
    var _tto = useState("1800"), toolTimeoutInput = _tto[0], setToolTimeoutInput = _tto[1];

    var reload = useCallback(function () {
      setLoading(true);
      setError(null);
      Promise.all([
        SDK.fetchJSON(API + "/status"),
        SDK.fetchJSON(API + "/models"),
      ])
        .then(function (pair) {
          var st = pair[0];
          setStatus(st);
          var lims = (st && st.npu_limits) || {};
          var gwh = (st && st.gateway_health) || {};
          var cLim = lims.chat_limit_percent !== undefined ? lims.chat_limit_percent : (gwh.npu_limit_percent !== undefined ? gwh.npu_limit_percent : 95);
          var iLim = lims.image_limit_percent !== undefined ? lims.image_limit_percent : (gwh.image_npu_limit_percent !== undefined ? gwh.image_npu_limit_percent : 85);
          setChatLimitInput(String(cLim));
          setImageLimitInput(String(iLim));
          var tos = (st && st.timeouts) || {};
          var iTo = tos.image_generation_timeout_seconds !== undefined ? tos.image_generation_timeout_seconds : (gwh.image_timeout_seconds !== undefined ? gwh.image_timeout_seconds : 1500);
          var tTo = tos.hermes_tool_timeout_seconds !== undefined ? tos.hermes_tool_timeout_seconds : 1800;
          setImageTimeoutInput(String(iTo));
          setToolTimeoutInput(String(tTo));
          setModels((pair[1] && pair[1].models) || []);
          setLoading(false);
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setLoading(false);
        });
    }, []);

    useEffect(function () { reload(); }, [reload]);

    function openEditor(model) {
      var p = model.profile || {};
      setEditing(model.model_id);
      setForm({
        temperature: p.temperature !== undefined ? String(p.temperature) : "",
        top_p: p.top_p !== undefined ? String(p.top_p) : "",
        min_p: p.min_p !== undefined ? String(p.min_p) : "",
        top_k: p.top_k !== undefined ? String(p.top_k) : "",
        presence_penalty: p.presence_penalty !== undefined ? String(p.presence_penalty) : "",
        frequency_penalty: p.frequency_penalty !== undefined ? String(p.frequency_penalty) : "",
        repetition_penalty: p.repetition_penalty !== undefined ? String(p.repetition_penalty) : "",
        max_tokens: p.max_tokens !== undefined ? String(p.max_tokens) : "",
        seed: p.seed !== undefined ? String(p.seed) : "",
        default_thinking: p.default_thinking || "",
        notes: p.notes || "",
      });
      setNotice(null);
    }

    function saveProfile(modelId) {
      setBusy(true);
      setError(null);
      var payload = {
        model_id: modelId,
        temperature: numOrNull(form.temperature),
        top_p: numOrNull(form.top_p),
        min_p: numOrNull(form.min_p),
        top_k: intOrNull(form.top_k),
        presence_penalty: numOrNull(form.presence_penalty),
        frequency_penalty: numOrNull(form.frequency_penalty),
        repetition_penalty: numOrNull(form.repetition_penalty),
        max_tokens: intOrNull(form.max_tokens),
        seed: intOrNull(form.seed),
        default_thinking: form.default_thinking || null,
        notes: form.notes || null,
      };
      postJSON("/profiles", payload)
        .then(function () {
          setNotice("Saved validated profile for " + modelId + " (active immediately on all Hermes chats).");
          setEditing(null);
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function applyPreset(modelId) {
      setBusy(true);
      setError(null);
      postJSON("/profiles/preset", { model_id: modelId })
        .then(function () {
          setNotice("Applied recommended preset for " + modelId + " (active immediately via llm_request middleware).");
          setEditing(null);
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function resetProfile(modelId) {
      setBusy(true);
      setError(null);
      postJSON("/profiles/reset", { model_id: modelId })
        .then(function () {
          setNotice("Reset profile for " + modelId + " to TiinyOS defaults.");
          setEditing(null);
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function switchMode(newMode) {
      setBusy(true);
      setError(null);
      postJSON("/mode", { residency_mode: newMode })
        .then(function () {
          var label = newMode === "single_model"
            ? "Single-Model Only (unloads idle other models before loading target model for max NPU speed)"
            : "Multi-Model Fit (default: keeps models resident while NPU headroom permits)";
          setNotice("NPU residency mode switched to: " + label);
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function saveNpuLimits(resetFlag) {
      setBusy(true);
      setError(null);
      var payload = resetFlag
        ? { reset: true }
        : {
            chat_limit_percent: numOrNull(chatLimitInput),
            image_limit_percent: numOrNull(imageLimitInput),
          };
      if (!resetFlag && (payload.chat_limit_percent === null || payload.image_limit_percent === null)) {
        setError("Enter valid numbers between 50 and 100 for both Chat and Image NPU limits.");
        setBusy(false);
        return;
      }
      postJSON("/limits", payload)
        .then(function (res) {
          setNotice(
            "NPU limits updated (Chat: " + res.chat_limit_percent + "% / Image: " + res.image_limit_percent + "%) — applied immediately by Tiiny Gateway (no restart needed)."
          );
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function saveTimeouts(resetFlag) {
      setBusy(true);
      setError(null);
      var payload = resetFlag
        ? { reset: true }
        : {
            image_generation_timeout_seconds: intOrNull(imageTimeoutInput),
            hermes_tool_timeout_seconds: intOrNull(toolTimeoutInput),
          };
      if (!resetFlag && (payload.image_generation_timeout_seconds === null || payload.hermes_tool_timeout_seconds === null)) {
        setError("Enter valid integer seconds (Image: 120-3600s, Hermes Tool: 180-3600s, Tool >= Image).");
        setBusy(false);
        return;
      }
      postJSON("/timeouts", payload)
        .then(function (res) {
          setNotice(
            "Timeouts updated (Image: " + res.image_generation_timeout_seconds + "s / Hermes Tool: " + res.hermes_tool_timeout_seconds + "s) — applied immediately (no restart needed)."
          );
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function setDefaultModel(modelId) {
      if (!modelId) return;
      setBusy(true);
      setError(null);
      postJSON("/default-model", { model_id: modelId })
        .then(function (res) {
          setNotice("Default chat model set to " + res.default_model + " — new WebApp & TUI chats will open with this model.");
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function toggleRememberLastChat(nextVal) {
      setBusy(true);
      setError(null);
      postJSON("/default-model", { remember_last_chat_model: !!nextVal })
        .then(function (res) {
          var stateLbl = res.remember_last_chat_model ? "ON (primary chat switches automatically update Default)" : "OFF (Default stays pinned unless changed here)";
          setNotice("Remember Last Chat Model: " + stateLbl);
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    function runSync(applyFlag) {
      setBusy(true);
      setError(null);
      postJSON("/sync", { apply: applyFlag })
        .then(function (res) {
          setNotice("Config sync (" + (applyFlag ? "APPLIED" : "DRY-RUN") + "): " + res.status + " (dead=" + res.confirmed_dead_count + ", modified=" + res.modified + ")");
          setBusy(false);
          reload();
        })
        .catch(function (err) {
          setError(String((err && err.message) || err));
          setBusy(false);
        });
    }

    var filtered = models.filter(function (m) {
      if (filter === "all") return true;
      return (m.routes || []).indexOf(filter) !== -1;
    });

    var gw = (status && status.gateway_health) || {};
    var ch = (status && status.config_health) || {};
    var residencyMode = (status && status.residency_mode) || "multi_fit";
    var defaultModel = (status && status.default_model) || "";
    var rememberLastChat = status && status.remember_last_chat_model !== undefined ? !!status.remember_last_chat_model : true;
    var chatModels = models.filter(function (m) {
      var r = m.routes || [];
      return m.installed_ready && r.indexOf("text") !== -1 && r.indexOf("prompt_enhance") === -1;
    });
    var hasDefaultInList = chatModels.some(function (m) { return m.model_id === defaultModel; });

    return h("div", { className: "space-y-4 p-4 max-w-6xl mx-auto" },
      h("div", { className: "flex items-center justify-between gap-2 flex-wrap" },
        h("div", null,
          h("h2", { className: "text-xl font-semibold flex items-center gap-2 flex-wrap" },
            "Tiiny Pocket Lab",
            h(Badge, { variant: "outline" }, "llm_request Middleware Active")
          ),
          h("p", { className: "text-xs text-muted-foreground" },
            "Per-model sampling & Thinking profiles apply automatically to Hermes WebApp (:9120), CLI, TUI & subagents. Explicit user choices always override.")
        ),
        h("div", { className: "flex gap-2" },
          h(Button, { variant: "outline", size: "sm", disabled: loading || busy, onClick: reload }, "Refresh"),
          h(Button, { variant: "outline", size: "sm", disabled: busy, onClick: function () { runSync(false); } }, "Dry-Run Sync"),
          h(Button, { size: "sm", disabled: busy, onClick: function () { runSync(true); } }, "Sync Models & Capabilities")
        )
      ),

      error && h("div", { className: "rounded-md border border-destructive/50 bg-destructive/10 px-3 py-2 text-sm text-destructive" }, error),
      notice && h("div", { className: "rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm" }, notice),

      status && status.ok && h(Card, null,
        h(CardHeader, null,
          h(CardTitle, { className: "text-base flex items-center justify-between gap-2 flex-wrap" },
            h("span", { className: "flex items-center gap-2" },
              "Gateway v" + (gw.version || "?"),
              h(Badge, { variant: gw.ok ? "default" : "destructive" }, gw.ok ? ("IDLE / OK (" + gw.phase + ")") : "UNHEALTHY")
            ),
            h("div", { className: "flex items-center gap-2" },
              h("span", { className: "text-xs text-muted-foreground" }, "NPU Mode:"),
              h(Button, {
                size: "sm",
                variant: residencyMode === "multi_fit" ? "default" : "outline",
                disabled: busy || residencyMode === "multi_fit",
                onClick: function () { switchMode("multi_fit"); },
              }, "Multi-Model (Default)"),
              h(Button, {
                size: "sm",
                variant: residencyMode === "single_model" ? "default" : "outline",
                disabled: busy || residencyMode === "single_model",
                onClick: function () { switchMode("single_model"); },
              }, "Single-Model Only")
            )
          )
        ),
        h(CardContent, { className: "space-y-4 text-sm" },
          h("div", { className: "grid grid-cols-1 md:grid-cols-3 gap-4" },
            h("div", null,
              h("div", { className: "text-xs text-muted-foreground" }, "NPU Allocation"),
              h("div", { className: "font-medium" }, (gw.resident_allocated_percent || 0) + "% / " + (gw.npu_limit_percent || 95) + "% chat (" + (gw.image_npu_limit_percent || 85) + "% image · headroom " + (gw.available_headroom_percent || 0) + "%)")
            ),
            h("div", null,
              h("div", { className: "text-xs text-muted-foreground" }, "Resident Models"),
              h("div", { className: "font-medium" }, (status.resident_models || []).join(", ") || "none")
            ),
            h("div", null,
              h("div", { className: "text-xs text-muted-foreground" }, "Config Health"),
              h("div", { className: "font-medium" }, (ch.status || "unchecked") + " (dead=" + (ch.confirmed_dead_count || 0) + ", profiles=" + (status.saved_profiles_count || 0) + ")")
            )
          ),
          h("div", { className: "border-t pt-3 flex flex-wrap items-end gap-3" },
            h("div", { className: "min-w-[260px] flex-1 max-w-md" },
              h(Label, { className: "text-xs" }, "Default Chat Model (new chats)"),
              h("select", {
                className: "w-full mt-1 rounded-md border bg-background px-2.5 py-1.5 text-sm font-mono",
                disabled: busy || chatModels.length === 0,
                value: defaultModel,
                onChange: function (e) { setDefaultModel(e.target.value); },
              },
                !defaultModel && h("option", { value: "" }, "(Select default chat model)"),
                defaultModel && !hasDefaultInList && h("option", { value: defaultModel }, defaultModel + " (not installed)"),
                chatModels.map(function (cm) {
                  return h("option", { key: cm.model_id, value: cm.model_id }, cm.model_id + (cm.resident ? " [RUNNING]" : ""));
                })
              )
            ),
            h(Button, {
              size: "sm",
              variant: rememberLastChat ? "default" : "outline",
              disabled: busy,
              onClick: function () { toggleRememberLastChat(!rememberLastChat); },
            }, rememberLastChat ? "Remember Last Chat: ON" : "Remember Last Chat: OFF"),
            h("span", { className: "text-xs text-muted-foreground" }, "Applies immediately. When ON, switching models in any primary chat updates Default automatically (subagents ignored; auto-heals if deleted).")
          ),
          h("div", { className: "border-t pt-3 flex flex-wrap items-end gap-3" },
            h("div", { className: "w-44" },
              h(Label, { className: "text-xs" }, "Chat NPU Limit (50–100%)"),
              h(Input, {
                type: "number",
                min: "50",
                max: "100",
                step: "1",
                disabled: busy,
                value: chatLimitInput,
                onChange: function (e) { setChatLimitInput(e.target.value); },
              })
            ),
            h("div", { className: "w-44" },
              h(Label, { className: "text-xs" }, "Image NPU Limit (50–100%)"),
              h(Input, {
                type: "number",
                min: "50",
                max: "100",
                step: "1",
                disabled: busy,
                value: imageLimitInput,
                onChange: function (e) { setImageLimitInput(e.target.value); },
              })
            ),
            h(Button, { size: "sm", disabled: busy, onClick: function () { saveNpuLimits(false); } }, "Apply NPU Limits"),
            h(Button, { size: "sm", variant: "outline", disabled: busy, onClick: function () { saveNpuLimits(true); } }, "Defaults (95% / 85%)"),
            h("span", { className: "text-xs text-muted-foreground" }, "Applies immediately without restarting gateway. Keep ≥15% headroom for image models to avoid diffusion OOM.")
          ),
          h("div", { className: "border-t pt-3 flex flex-wrap items-end gap-3" },
            h("div", { className: "w-48" },
              h(Label, { className: "text-xs" }, "Image Gen Timeout (120–3600s)"),
              h(Input, {
                type: "number",
                min: "120",
                max: "3600",
                step: "30",
                disabled: busy,
                value: imageTimeoutInput,
                onChange: function (e) { setImageTimeoutInput(e.target.value); },
              })
            ),
            h("div", { className: "w-48" },
              h(Label, { className: "text-xs" }, "Hermes Tool Timeout (180–3600s)"),
              h(Input, {
                type: "number",
                min: "180",
                max: "3600",
                step: "30",
                disabled: busy,
                value: toolTimeoutInput,
                onChange: function (e) { setToolTimeoutInput(e.target.value); },
              })
            ),
            h(Button, { size: "sm", disabled: busy, onClick: function () { saveTimeouts(false); } }, "Apply Timeouts"),
            h(Button, { size: "sm", variant: "outline", disabled: busy, onClick: function () { saveTimeouts(true); } }, "Defaults (1500s / 1800s)"),
            h("span", { className: "text-xs text-muted-foreground" }, "Applies immediately (no restart). Allows slow 2K local NPU renders to finish; Stop button still cancels in ~1s.")
          )
        )
      ),

      h("div", { className: "flex items-center gap-2" },
        ["text", "image_generate", "all"].map(function (tabKey) {
          var label = tabKey === "text" ? "Chat Models" : (tabKey === "image_generate" ? "Image Models" : "All (" + models.length + ")");
          return h(Button, {
            key: tabKey,
            size: "sm",
            variant: filter === tabKey ? "default" : "outline",
            onClick: function () { setFilter(tabKey); },
          }, label);
        })
      ),

      h("div", { className: "space-y-3" },
        filtered.map(function (m) {
          var isEditing = editing === m.model_id;
          var routesArr = m.routes || [];
          var isChat = routesArr.indexOf("text") !== -1;
          var isPrimaryChat = isChat && routesArr.indexOf("prompt_enhance") === -1;
          var isDefault = isPrimaryChat && defaultModel && m.model_id === defaultModel;
          var ctxStr = m.declared_input_limit ? Math.round(m.declared_input_limit / 1024) + "K" : "-";
          var npuStr = m.npu_usage !== null && m.npu_usage !== undefined ? m.npu_usage + "% NPU" : "-";
          return h(Card, { key: m.model_id },
            h(CardContent, { className: "p-4 space-y-3" },
              h("div", { className: "flex items-start justify-between gap-2 flex-wrap" },
                h("div", { className: "space-y-1" },
                  h("div", { className: "font-mono text-sm font-semibold flex items-center gap-2 flex-wrap" },
                    m.model_id,
                    isDefault && h(Badge, { variant: "default" }, "DEFAULT"),
                    m.resident && h(Badge, { variant: "default" }, "RUNNING"),
                    !m.resident && h(Badge, { variant: "secondary" }, m.status),
                    m.profile && h(Badge, { variant: "outline" }, "Custom Profile")
                  ),
                  h("div", { className: "text-xs text-muted-foreground" },
                    npuStr + " · Context: " + ctxStr + " · Routes: " + (routesArr.join(", ") || "none") +
                    (m.thinking_modes && m.thinking_modes.length ? " · Thinking: " + m.thinking_modes.join(", ") : "")
                  ),
                  m.profile && h("div", { className: "text-xs font-mono bg-muted/40 rounded px-2 py-1 mt-1" }, JSON.stringify(m.profile))
                ),
                isChat && h("div", { className: "flex gap-2 flex-wrap" },
                  isPrimaryChat && !isDefault && m.installed_ready && h(Button, { size: "sm", variant: "outline", disabled: busy, onClick: function () { setDefaultModel(m.model_id); } }, "Set as Default"),
                  m.recommended_preset && h(Button, { size: "sm", variant: "outline", disabled: busy, onClick: function () { applyPreset(m.model_id); } }, "Recommended Preset"),
                  h(Button, { size: "sm", variant: isEditing ? "secondary" : "outline", onClick: function () { isEditing ? setEditing(null) : openEditor(m); } }, isEditing ? "Close" : "Configure")
                )
              ),

              isEditing && h("div", { className: "border-t pt-3 grid grid-cols-1 md:grid-cols-3 gap-3 text-sm" },
                h("div", null,
                  h(Label, null, "Default Thinking (live /catalog)"),
                  h("select", {
                    className: "w-full mt-1 rounded-md border bg-background px-2 py-1.5 text-sm",
                    value: form.default_thinking,
                    onChange: function (e) { setForm(Object.assign({}, form, { default_thinking: e.target.value })); },
                  },
                    h("option", { value: "" }, "(Device default)"),
                    (m.thinking_modes || []).map(function (mode) {
                      return h("option", { key: mode, value: mode }, mode);
                    })
                  )
                ),
                h("div", null,
                  h(Label, null, "Temperature (0.0 – 2.0)"),
                  h(Input, { type: "number", step: "0.05", placeholder: "e.g. 0.7", value: form.temperature, onChange: function (e) { setForm(Object.assign({}, form, { temperature: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Top-P (0.0 – 1.0)"),
                  h(Input, { type: "number", step: "0.01", placeholder: "e.g. 0.95", value: form.top_p, onChange: function (e) { setForm(Object.assign({}, form, { top_p: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Min-P (0.0 – 1.0)"),
                  h(Input, { type: "number", step: "0.01", placeholder: "e.g. 0.05", value: form.min_p, onChange: function (e) { setForm(Object.assign({}, form, { min_p: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Top-K (0 – 1000)"),
                  h(Input, { type: "number", step: "1", placeholder: "e.g. 20", value: form.top_k, onChange: function (e) { setForm(Object.assign({}, form, { top_k: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Presence Penalty (-2.0 – 2.0)"),
                  h(Input, { type: "number", step: "0.1", placeholder: "e.g. 1.5 for Qwen4", value: form.presence_penalty, onChange: function (e) { setForm(Object.assign({}, form, { presence_penalty: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Frequency Penalty (-2.0 – 2.0)"),
                  h(Input, { type: "number", step: "0.1", placeholder: "optional", value: form.frequency_penalty, onChange: function (e) { setForm(Object.assign({}, form, { frequency_penalty: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Repetition Penalty (0.1 – 5.0)"),
                  h(Input, { type: "number", step: "0.05", placeholder: "e.g. 1.0", value: form.repetition_penalty, onChange: function (e) { setForm(Object.assign({}, form, { repetition_penalty: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Max Output Tokens"),
                  h(Input, { type: "number", step: "256", placeholder: "optional (e.g. 8192)", value: form.max_tokens, onChange: function (e) { setForm(Object.assign({}, form, { max_tokens: e.target.value })); } })
                ),
                h("div", null,
                  h(Label, null, "Seed (deterministic)"),
                  h(Input, { type: "number", step: "1", placeholder: "optional integer", value: form.seed, onChange: function (e) { setForm(Object.assign({}, form, { seed: e.target.value })); } })
                ),
                h("div", { className: "md:col-span-2" },
                  h(Label, null, "Notes"),
                  h(Input, { type: "text", placeholder: "Optional note for this model profile", value: form.notes, onChange: function (e) { setForm(Object.assign({}, form, { notes: e.target.value })); } })
                ),
                h("div", { className: "md:col-span-3 flex gap-2 justify-end" },
                  m.profile && h(Button, { size: "sm", variant: "destructive", disabled: busy, onClick: function () { resetProfile(m.model_id); } }, "Reset to Default"),
                  h(Button, { size: "sm", disabled: busy, onClick: function () { saveProfile(m.model_id); } }, "Save Profile")
                )
              )
            )
          );
        })
      )
    );
  }

  window.__HERMES_PLUGINS__.register("tiiny-integration", TiinyLabPage);
})();
