/* --frontend webrtc の音声層。会話音声をブラウザ⇄OpenAI の WebRTC 直結で
 * 運ぶ(サーバー・ブラウザ構成)。SDP 交換は Noemia サーバーの
 * POST /webrtc-offer が仲介するので、API キーはブラウザに来ない。
 *
 * - エコーはブラウザの AEC(getUserMedia の echoCancellation)が処理する。
 *   スピーカー運用でもループしない——Python 直取り構成との最大の違い。
 * - イベント(転写・委譲)は Python がサイドバンドで受けるので、ここでは
 *   データチャネルを開くだけで中身は扱わない。
 * - マイクのミュート・⏸(ポーズ)は control_state の往復で同期される
 *   (app.js が setMicMuted / setPaused を呼ぶ)。⏸ は実時間ストリームの
 *   ため「続きから再開」はできず、無音化のみ(その間の音声は失われる)。
 *
 * app.js から: control_state に frontend:"webrtc" が来たら start()。
 */
window.NoemiaWebRTC = (() => {
  let pc = null;
  let micStream = null;
  let audioEl = null;
  let starting = false;
  let connected = false;
  let levelCtx = null;
  let levelTimers = [];

  function notify(text) {
    // 失敗をコンソールだけに埋めない(「黙って何も起きない」が最悪)。
    console.warn("[webrtc]", text);
    if (typeof appendNotice === "function") {
      try { appendNotice("🎙 " + text); } catch (e) {}
    }
  }

  // ヘッダの波形(マイク・AI)を実際の音声レベルから点ける。
  // Python がマイクを直取りする構成と違い、ここを通さないと
  // 「マイクが生きているか」が転写の到着(数秒遅れ)まで分からない。
  function monitorLevels() {
    try {
      levelCtx = new AudioContext();
      const resume = () => levelCtx.resume().catch(() => {});
      resume();  // マイク取得済みのページは許可される。念のため click でも
      document.addEventListener("click", resume);
      const watch = (stream, role, threshold) => {
        const src = levelCtx.createMediaStreamSource(stream);
        const an = levelCtx.createAnalyser();
        an.fftSize = 1024;
        src.connect(an);
        const buf = new Float32Array(an.fftSize);
        let active = false;
        let lastVoice = 0;
        levelTimers.push(setInterval(() => {
          an.getFloatTimeDomainData(buf);
          let peak = 0;
          for (let i = 0; i < buf.length; i++) {
            const v = Math.abs(buf[i]);
            if (v > peak) peak = v;
          }
          const now = performance.now();
          if (peak > threshold) lastVoice = now;
          const next = now - lastVoice < 400;
          if (next !== active) {
            active = next;
            if (typeof window.noemiaLocalSpeaking === "function") {
              window.noemiaLocalSpeaking(role, active);
            }
          }
        }, 120));
      };
      watch(micStream, "user", 0.02);
      if (audioEl && audioEl.srcObject) {
        watch(audioEl.srcObject, "assistant", 0.01);
      } else if (audioEl) {
        // AI のトラックは answer の適用後に届く
        pc.addEventListener("track", () => {
          if (audioEl.srcObject) watch(audioEl.srcObject, "assistant", 0.01);
        }, { once: true });
      }
    } catch (err) {
      console.warn("[webrtc] レベル監視を開始できません:", err);
    }
  }

  async function getMic() {
    // ?fakemic=1 のときはマイクの代わりに録音済み音声(web/test_speech.wav)を
    // ループ再生で送る——権限ダイアログ無しで接続経路を通しで検証する
    // スモークテスト用(自動テスト・ヘッドレス環境から使う)。
    if (new URLSearchParams(location.search).has("fakemic")) {
      const ctx = new AudioContext({ sampleRate: 24000 });
      const resume = () => ctx.resume().catch(() => {});
      resume();
      document.addEventListener("click", resume);  // ジェスチャ後に確実に動かす
      const data = await fetch("/static/test_speech.wav").then((r) => r.arrayBuffer());
      const buf = await ctx.decodeAudioData(data);
      const dest = ctx.createMediaStreamDestination();
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.loop = true;   // 沈黙はファイル側に埋めてある([[slnc]])
      src.connect(dest);
      src.start();
      return dest.stream;
    }
    return navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
  }

  async function start() {
    if (starting || connected) return;
    starting = true;
    try {
      audioEl = document.createElement("audio");
      audioEl.autoplay = true;
      audioEl.style.display = "none";
      document.body.appendChild(audioEl);

      pc = new RTCPeerConnection();
      micStream = await getMic();
      const micLabel = (micStream.getAudioTracks()[0] || {}).label || "(不明)";
      console.log("[webrtc] マイク:", micLabel);
      micStream.getAudioTracks().forEach((t) => pc.addTrack(t, micStream));
      pc.addEventListener("track", (event) => {
        audioEl.srcObject = new MediaStream([event.track]);
        // マイク取得済みのページは音声の自動再生が許可される(Chrome の
        // autoplay 方針)。念のため失敗したら1回だけ再試行する。
        audioEl.play().catch(() => setTimeout(() => audioEl.play().catch(() => {}), 500));
      });
      // イベントは Python のサイドバンドが受ける。チャネルは開けておくだけ
      // (WebRTC の SDP にデータチャネルを含めるため)。
      pc.createDataChannel("oai-events");

      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      // ICE 候補が出揃うのを少し待つ(トリクル非対応の相手への定石)。
      await new Promise((resolve) => {
        if (pc.iceGatheringState === "complete") return resolve();
        const timer = setTimeout(resolve, 1500);
        pc.addEventListener("icegatheringstatechange", () => {
          if (pc.iceGatheringState === "complete") {
            clearTimeout(timer);
            resolve();
          }
        });
      });

      const response = await fetch("/webrtc-offer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sdp: pc.localDescription.sdp }),
      });
      const result = await response.json();
      if (!result.ok) {
        notify("音声セッションの確立に失敗: " + result.error);
        cleanup();
        return;
      }
      await pc.setRemoteDescription({ type: "answer", sdp: result.sdp });
      connected = true;
      console.log("[webrtc] 音声が繋がりました:", result.session_id,
                  "マイク:", micLabel);
      monitorLevels();
    } catch (err) {
      notify("音声の確立に失敗: " + (err && err.message ? err.message : err));
      cleanup();
    } finally {
      starting = false;
    }
  }

  function cleanup() {
    levelTimers.forEach((t) => clearInterval(t));
    levelTimers = [];
    if (levelCtx) { levelCtx.close().catch(() => {}); levelCtx = null; }
    if (micStream) micStream.getTracks().forEach((t) => t.stop());
    if (pc) pc.close();
    if (audioEl) audioEl.remove();
    pc = null; micStream = null; audioEl = null; connected = false;
  }

  function setMicMuted(mutedFlag) {
    if (!micStream) return;
    micStream.getAudioTracks().forEach((t) => { t.enabled = !mutedFlag; });
  }

  function setPaused(pausedFlag) {
    // 実時間ストリームなので「続きから再開」はできない。無音化のみ。
    if (audioEl) audioEl.muted = Boolean(pausedFlag);
  }

  async function stats() {
    // 接続診断(コンソールから await NoemiaWebRTC.stats())。
    // audioBytesSent が増え続けていればマイク音声は OpenAI へ届いている。
    if (!pc) return { connected, state: "no-connection" };
    const out = {
      connected,
      state: pc.connectionState,
      ice: pc.iceConnectionState,
      micTracks: micStream ? micStream.getAudioTracks().map(
        (t) => ({ enabled: t.enabled, muted: t.muted, state: t.readyState })) : [],
      audioBytesSent: 0,
      audioBytesReceived: 0,
    };
    const report = await pc.getStats();
    report.forEach((s) => {
      if (s.type === "outbound-rtp" && s.kind === "audio") {
        out.audioBytesSent = s.bytesSent || 0;
        out.audioLevelHeader = s.audioLevel;
      }
      if (s.type === "inbound-rtp" && s.kind === "audio") {
        out.audioBytesReceived = s.bytesReceived || 0;
      }
      if (s.type === "media-source" && s.kind === "audio") {
        out.micLevel = s.audioLevel;  // いまのマイク入力レベル(0〜1)
      }
    });
    return out;
  }

  // _debug はコンソール診断用(stats() と併用)。UI からは使わない。
  return { start, setMicMuted, setPaused, cleanup, stats,
           _debug: () => ({ pc, micStream, audioEl }) };
})();
