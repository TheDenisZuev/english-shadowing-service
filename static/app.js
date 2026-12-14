let sentences = [];
let defaultSentences = [];
let currentIndex = 0;
let mediaRecorder = null;
let recordedChunks = [];
let stream = null;
let isRecording = false;
let selectedMimeType = "";

const sentenceEl = document.getElementById("sentence");
const positionEl = document.getElementById("position");
const recognizedEl = document.getElementById("recognized");
const scoreEl = document.getElementById("score");
const statusEl = document.getElementById("status");
const recordBtn = document.getElementById("recordBtn");
const nextBtn = document.getElementById("nextBtn");
const speakBtn = document.getElementById("speakBtn");
const thresholdInput = document.getElementById("thresholdInput");
const thresholdValue = document.getElementById("thresholdValue");
const shadowingTabBtn = document.getElementById("shadowingTabBtn");
const videoTabBtn = document.getElementById("videoTabBtn");
const shadowingPanel = document.getElementById("shadowingPanel");
const videoPanel = document.getElementById("videoPanel");
const videoInput = document.getElementById("videoInput");
const videoProcessBtn = document.getElementById("videoProcessBtn");
const videoStatus = document.getElementById("videoStatus");
const videoLinks = document.getElementById("videoLinks");
const videoProgress = document.getElementById("videoProgress");
const sourceLanguage = document.getElementById("sourceLanguage");
const targetLanguage = document.getElementById("targetLanguage");
const sourceSrtOutput = document.getElementById("sourceSrtOutput");
const translatedSrtOutput = document.getElementById("translatedSrtOutput");
const audioOutput = document.getElementById("audioOutput");
const videoOutput = document.getElementById("videoOutput");
const srtInput = document.getElementById("srtInput");
const srtTranslateBtn = document.getElementById("srtTranslateBtn");
const srtStatus = document.getElementById("srtStatus");
const srtLinks = document.getElementById("srtLinks");
const videoDropZone = document.getElementById("videoDropZone");
const srtDropZone = document.getElementById("srtDropZone");
const videoFileName = document.getElementById("videoFileName");
const srtFileName = document.getElementById("srtFileName");
const customSentencesInput = document.getElementById("customSentencesInput");
const applySentencesBtn = document.getElementById("applySentencesBtn");
const resetSentencesBtn = document.getElementById("resetSentencesBtn");

function currentSentence() {
  return sentences[currentIndex] || "";
}

function parseCustomSentences(rawText) {
  return rawText
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function setSentences(newSentences) {
  sentences = newSentences;
  currentIndex = 0;
  renderSentence();
  recognizedEl.textContent = "-";
  scoreEl.textContent = "Score: -";
}

function renderSentence() {
  sentenceEl.textContent = currentSentence() || "No sentences found.";
  positionEl.textContent = `${Math.min(currentIndex + 1, sentences.length)} / ${sentences.length}`;
}

function setStatus(text) {
  statusEl.textContent = text;
}

function setVideoStatus(text) {
  videoStatus.textContent = text;
}

function setVideoProgress(value) {
  videoProgress.style.width = `${Math.max(0, Math.min(100, value || 0))}%`;
}

function renderLinks(container, files) {
  container.innerHTML = "";
  Object.values(files || {}).forEach((fileInfo) => {
    if (!fileInfo || !fileInfo.url) return;
    const a = document.createElement("a");
    a.href = fileInfo.url;
    a.textContent = fileInfo.name;
    a.className = "result-link";
    a.target = "_blank";
    a.rel = "noopener";
    container.appendChild(a);
  });
}

function setupDropZone(input, zone, fileNameEl) {
  ["dragenter", "dragover"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.remove("drag-over");
    });
  });
  zone.addEventListener("drop", (event) => {
    const files = event.dataTransfer.files;
    if (!files || !files.length) return;
    input.files = files;
    updateFileName(input, fileNameEl);
  });
  input.addEventListener("change", () => updateFileName(input, fileNameEl));
}

function updateFileName(input, fileNameEl) {
  fileNameEl.textContent = input.files && input.files[0] ? input.files[0].name : "";
}

setupDropZone(videoInput, videoDropZone, videoFileName);
setupDropZone(srtInput, srtDropZone, srtFileName);

function setTab(tab) {
  if (tab === "video") {
    shadowingPanel.classList.add("hidden");
    videoPanel.classList.remove("hidden");
    shadowingTabBtn.classList.remove("active");
    videoTabBtn.classList.add("active");
    return;
  }
  videoPanel.classList.add("hidden");
  shadowingPanel.classList.remove("hidden");
  videoTabBtn.classList.remove("active");
  shadowingTabBtn.classList.add("active");
}

function speakSentence() {
  const text = currentSentence();
  if (!text) {
    return;
  }
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "en-US";
  utterance.rate = 0.95;
  window.speechSynthesis.speak(utterance);
}

function nextSentence(autoPlay = true) {
  if (!sentences.length) {
    return;
  }
  currentIndex = (currentIndex + 1) % sentences.length;
  renderSentence();
  recognizedEl.textContent = "-";
  scoreEl.textContent = "Score: -";
  setStatus("Moved to next");
  if (autoPlay) {
    speakSentence();
  }
}

async function ensureMic() {
  if (stream) {
    return stream;
  }
  stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  return stream;
}

async function startRecording() {
  const micStream = await ensureMic();
  recordedChunks = [];

  const mimeCandidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
  ];

  selectedMimeType = "";
  for (const mime of mimeCandidates) {
    if (window.MediaRecorder.isTypeSupported(mime)) {
      selectedMimeType = mime;
      break;
    }
  }

  mediaRecorder = selectedMimeType
    ? new MediaRecorder(micStream, { mimeType: selectedMimeType })
    : new MediaRecorder(micStream);

  mediaRecorder.ondataavailable = (event) => {
    if (event.data && event.data.size > 0) {
      recordedChunks.push(event.data);
    }
  };

  mediaRecorder.onstop = async () => {
    const blobType = selectedMimeType || (recordedChunks[0] && recordedChunks[0].type) || "audio/webm";
    const blob = new Blob(recordedChunks, { type: blobType });
    await sendForTranscription(blob);
  };

  mediaRecorder.start();
  isRecording = true;
  recordBtn.textContent = "Stop recording";
  setStatus("Recording...");
}

function stopRecording() {
  if (mediaRecorder && isRecording) {
    mediaRecorder.stop();
  }
  isRecording = false;
  recordBtn.textContent = "Start recording";
  setStatus("Processing...");
}

async function sendForTranscription(blob) {
  const formData = new FormData();
  const ext = blob.type.includes("mp4") ? "m4a" : blob.type.includes("ogg") ? "ogg" : "webm";
  formData.append("audio", blob, `recording.${ext}`);
  formData.append("expected", currentSentence());
  formData.append("language", "en");
  formData.append("threshold", thresholdInput.value);

  try {
    const response = await fetch("/api/transcribe", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) {
      throw new Error(`Server error: ${response.status}`);
    }

    const data = await response.json();
    recognizedEl.textContent = data.recognized || "(empty)";
    scoreEl.textContent = `Score: ${data.score} (threshold ${data.threshold})`;

    if (data.auto_next) {
      setStatus("Good match, auto-next");
      setTimeout(() => nextSentence(true), 400);
    } else {
      setStatus("Try again");
    }
  } catch (error) {
    setStatus("Transcription failed");
    recognizedEl.textContent = error.message;
  }
}

recordBtn.addEventListener("click", async () => {
  try {
    if (!window.MediaRecorder) {
      throw new Error("MediaRecorder is not supported in this browser.");
    }
    if (!isRecording) {
      await startRecording();
    } else {
      stopRecording();
    }
  } catch (error) {
    setStatus("Microphone error");
    recognizedEl.textContent = error.message;
  }
});

nextBtn.addEventListener("click", () => nextSentence(true));
speakBtn.addEventListener("click", speakSentence);

thresholdInput.addEventListener("input", () => {
  thresholdValue.textContent = Number(thresholdInput.value).toFixed(2);
});

applySentencesBtn.addEventListener("click", () => {
  const custom = parseCustomSentences(customSentencesInput.value || "");
  if (!custom.length) {
    setStatus("Add at least one sentence.");
    return;
  }
  setSentences(custom);
  setStatus("Custom sentences loaded");
  speakSentence();
});

resetSentencesBtn.addEventListener("click", () => {
  setSentences([...defaultSentences]);
  setStatus("Default sentences restored");
  if (sentences.length) {
    speakSentence();
  }
});

shadowingTabBtn.addEventListener("click", () => setTab("shadowing"));
videoTabBtn.addEventListener("click", () => setTab("video"));

function renderVideoLinks(files) {
  const entries = [
    ["Subtitled video", files.subtitled_video],
    ["Source SRT", files.source_srt],
    ["Translated SRT", files.translated_srt],
    ["Translated Audio", files.russian_audio],
  ];
  videoLinks.innerHTML = "";
  entries.forEach(([label, fileInfo]) => {
    if (!fileInfo || !fileInfo.url) {
      return;
    }
    const a = document.createElement("a");
    a.href = fileInfo.url;
    a.textContent = `${label}: ${fileInfo.name}`;
    a.className = "result-link";
    a.target = "_blank";
    a.rel = "noopener";
    videoLinks.appendChild(a);
  });
}

async function pollVideoTask(taskId) {
  while (true) {
    const res = await fetch(`/api/video-process/${taskId}`);
    if (!res.ok) {
      throw new Error(`Status error: ${res.status}`);
    }
    const data = await res.json();
    setVideoProgress(data.progress || 0);
    setVideoStatus(data.message || data.status || "Processing...");

    if (data.status === "completed") {
      renderVideoLinks(data.files || {});
      return;
    }
    if (data.status === "failed") {
      throw new Error(data.message || "Processing failed");
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}

videoProcessBtn.addEventListener("click", async () => {
  try {
    const file = videoInput.files && videoInput.files[0];
    if (!file) {
      setVideoStatus("Choose a video file first.");
      return;
    }
    videoLinks.innerHTML = "";
    setVideoProgress(0);
    setVideoStatus("Uploading...");
    const formData = new FormData();
    formData.append("video", file, file.name);
    formData.append("source_language", sourceLanguage.value);
    formData.append("target_language", targetLanguage.value);
    formData.append("generate_source_srt", sourceSrtOutput.checked);
    formData.append("generate_translated_srt", translatedSrtOutput.checked);
    formData.append("generate_audio", audioOutput.checked);
    formData.append("export_video", videoOutput.checked);

    const startRes = await fetch("/api/video-process", {
      method: "POST",
      body: formData,
    });
    if (!startRes.ok) {
      throw new Error(`Start error: ${startRes.status}`);
    }
    const startData = await startRes.json();
    setVideoStatus("Processing started...");
    await pollVideoTask(startData.task_id);
    setVideoStatus("Done. Files are ready.");
  } catch (error) {
    setVideoProgress(0);
    setVideoStatus(`Error: ${error.message}`);
  }
});

srtTranslateBtn.addEventListener("click", async () => {
  try {
    const file = srtInput.files && srtInput.files[0];
    if (!file) {
      srtStatus.textContent = "Choose an SRT file first.";
      return;
    }
    srtLinks.innerHTML = "";
    srtStatus.textContent = "Uploading...";
    const formData = new FormData();
    formData.append("subtitle", file, file.name);
    formData.append("source_language", sourceLanguage.value);
    formData.append("target_language", targetLanguage.value);
    const response = await fetch("/api/subtitle-translate", { method: "POST", body: formData });
    if (!response.ok) throw new Error(`Start error: ${response.status}`);
    const { task_id: taskId } = await response.json();
    while (true) {
      const statusResponse = await fetch(`/api/video-process/${taskId}`);
      if (!statusResponse.ok) throw new Error(`Status error: ${statusResponse.status}`);
      const data = await statusResponse.json();
      srtStatus.textContent = data.message || data.status || "Processing...";
      if (data.status === "completed") {
        renderLinks(srtLinks, data.files);
        return;
      }
      if (data.status === "failed") throw new Error(data.message || "Translation failed");
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  } catch (error) {
    srtStatus.textContent = `Error: ${error.message}`;
  }
});

async function init() {
  setStatus("Loading sentences...");
  const response = await fetch("/api/sentences");
  const data = await response.json();
  defaultSentences = data.sentences || [];
  setSentences([...defaultSentences]);
  setStatus("Ready");
  if (sentences.length) {
    speakSentence();
  }
}

init().catch((error) => {
  setStatus("Init failed");
  recognizedEl.textContent = error.message;
});
