// offscreen.js - Silent Audio Player
let audioContext = null;
let oscillator = null;

// Listen for messages from background.js
chrome.runtime.onMessage.addListener(handleMessage);

function handleMessage(message, sender, sendResponse) {
    console.log("[Offscreen] Received message:", message);
    if (message.target !== "offscreen") return;

    if (message.type === "play_audio") {
        console.log("[Offscreen] Command: PLAY AUDIO");
        playAudio();
        sendResponse({ status: "playing" });
    } else if (message.type === "stop_audio") {
        console.log("[Offscreen] Command: STOP AUDIO");
        stopAudio();
        sendResponse({ status: "stopped" });
    }
}

// Web Worker Heartbeat (The Nuclear Option)
let heartbeatWorker = null;

function startHeartbeat() {
    if (heartbeatWorker) return;

    const workerCode = `
        setInterval(() => {
            postMessage("thump");
        }, 1000);
    `;

    const blob = new Blob([workerCode], { type: "application/javascript" });
    heartbeatWorker = new Worker(URL.createObjectURL(blob));

    heartbeatWorker.onmessage = (e) => {
        // Just listening keeps the event loop active
        if (Math.random() > 0.9) {
            console.log("[Offscreen] Heartbeat thump... (Keeping alive)");
        }
    };
    console.log("[Offscreen] Nuclear Heartbeat Engage ☢️");
}

function stopHeartbeat() {
    if (heartbeatWorker) {
        heartbeatWorker.terminate();
        heartbeatWorker = null;
    }
}

function playAudio() {
    startHeartbeat(); // Combined strategy: Audio + Active Worker

    if (audioContext && audioContext.state === 'running') return;
    // ... rest of audio logic

    // Create AudioContext if null
    if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
    }

    // Ensure it's active
    if (audioContext.state === 'suspended') {
        audioContext.resume();
    }

    // Create a new oscillator if needed (oscillators can only be started once)
    if (oscillator) {
        try { oscillator.stop(); } catch (e) { }
        oscillator.disconnect();
    }

    oscillator = audioContext.createOscillator();
    oscillator.type = 'square'; // Square wave might be more "active"
    oscillator.frequency.value = 10; // 10Hz (Sub-bass, inaudible)

    const gainNode = audioContext.createGain();
    gainNode.gain.value = 0.01; // Increased volume slightly (1%) to bypass power saving

    oscillator.connect(gainNode);
    gainNode.connect(audioContext.destination);

    oscillator.start();
    console.log(`[Offscreen] Silent audio STARTED. State: ${audioContext.state}`);
}

function stopAudio() {
    stopHeartbeat();
    if (oscillator) {
        oscillator.stop();
        oscillator.disconnect();
        oscillator = null;
    }
    if (audioContext) {
        audioContext.close();
        audioContext = null;
    }
    console.log("[Offscreen] Silent audio STOPPED");
}

// Keep-alive loop if needed
setInterval(() => {
    if (audioContext && audioContext.state === 'suspended') {
        audioContext.resume();
    }
}, 30000);
