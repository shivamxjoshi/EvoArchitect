const repo = "shivamxjoshi/EvoArchitect";
const byId = (id) => document.getElementById(id);

function card(title, details, rationale) {
  const article = document.createElement("article");
  article.className = "card";
  const heading = document.createElement("h3");
  heading.textContent = title || "Untitled directive";
  article.append(heading);
  const description = document.createElement("p");
  description.textContent = details || "No details provided.";
  article.append(description);
  if (rationale) {
    const why = document.createElement("p");
    why.textContent = `Why: ${rationale}`;
    article.append(why);
  }
  return article;
}

async function loadState() {
  try {
    const [roadmapResponse, pendingResponse, telemetryResponse] = await Promise.all([
      fetch("data/roadmap.json?v=1", { cache: "no-store" }),
      fetch("data/pending_directives.json?v=1", { cache: "no-store" }),
      fetch("data/router_telemetry.json?v=1", { cache: "no-store" }),
    ]);
    const roadmap = roadmapResponse.ok ? await roadmapResponse.json() : {};
    const pending = pendingResponse.ok ? await pendingResponse.json() : [];
    const telemetry = telemetryResponse.ok ? await telemetryResponse.json() : { requests: [] };
    const latest = (telemetry.requests || []).slice().reverse().find(
      (entry) => ["ok", "ok_after_failover"].includes(entry.outcome),
    );
    byId("provider").textContent = latest?.provider || roadmap.active_provider || "Not used yet";
    byId("ability-count").textContent = String(roadmap.abilities_audited ?? 0);
    byId("updated").textContent = roadmap.generated_at
      ? new Date(roadmap.generated_at).toLocaleString()
      : "Not generated yet";
    byId("roadmap-summary").textContent = roadmap.summary || "Run the Scientist workflow to generate a roadmap.";
    (roadmap.directives || []).forEach((item) => {
      const inputs = Array.isArray(item.inputs) ? item.inputs.join(", ") : "";
      const outputs = Array.isArray(item.expected_outputs) ? item.expected_outputs.join(", ") : "";
      byId("roadmap").append(card(item.name, `${item.domain_lobe || "general"} · Inputs: ${inputs} · Outputs: ${outputs}`, item.rationale));
    });
    (pending.length ? pending : roadmap.directives || []).forEach((item) => {
      byId("directives").append(card(item.name, `${item.domain_lobe || "general"} · ${JSON.stringify(item.expected_outputs || [])}`, item.rationale));
    });
    if (!byId("roadmap").childElementCount) byId("roadmap").textContent = "No roadmap directives available.";
    if (!byId("directives").childElementCount) byId("directives").textContent = "No pending directives.";
  } catch {
    byId("provider").textContent = "Unavailable";
    byId("ability-count").textContent = "Unavailable";
    byId("roadmap-summary").textContent = "Could not load repository state.";
  }
}

byId("api-key").value = localStorage.getItem("evoarchitect-gemini-key") || "";
byId("save-key").addEventListener("click", () => {
  const key = byId("api-key").value.trim();
  if (key) localStorage.setItem("evoarchitect-gemini-key", key);
  byId("goal-result").textContent = key ? "Key saved in this browser." : "Enter a key first.";
});
byId("clear-key").addEventListener("click", () => {
  localStorage.removeItem("evoarchitect-gemini-key");
  byId("api-key").value = "";
  byId("goal-result").textContent = "Local key cleared.";
});
byId("run-goal").addEventListener("click", async () => {
  const goal = byId("goal").value.trim();
  const key = byId("api-key").value.trim();
  if (!goal || !key) {
    byId("goal-result").textContent = "Enter a goal and your optional Gemini key.";
    return;
  }
  byId("goal-result").textContent = "Planning…";
  try {
    const response = await fetch("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` },
      body: JSON.stringify({
        model: "gemini-2.5-flash-lite",
        messages: [{ role: "user", content: `Return a concise, actionable plan for this goal. Do not claim to execute it.\n\n${goal}` }],
      }),
    });
    if (!response.ok) throw new Error(`Provider returned HTTP ${response.status}`);
    const data = await response.json();
    byId("goal-result").textContent = data.choices?.[0]?.message?.content || "No plan returned.";
  } catch (error) {
    byId("goal-result").textContent = `Planning failed: ${error.message}`;
  }
});
byId("issue-goal").addEventListener("click", () => {
  const goal = byId("goal").value.trim();
  if (!goal) {
    byId("goal-result").textContent = "Enter a goal before creating a directive.";
    return;
  }
  const url = new URL(`https://github.com/${repo}/issues/new`);
  url.searchParams.set("title", `Agent goal: ${goal.slice(0, 100)}`);
  url.searchParams.set("body", goal);
  url.searchParams.set("labels", "agent-goal");
  window.open(url.toString(), "_blank", "noopener,noreferrer");
});

loadState();
