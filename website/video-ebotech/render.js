// Render anim.html + voice.wav -> EBO_TECH_Reel_45s.mp4 (1080x1920, 30 fps)
// Pakai: node render.js [timeline.json] [voice.wav] [output.mp4]
const { chromium } = require('playwright');
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const HERE = __dirname, FPS = 30;
const tl = process.argv[2] || path.join(HERE, 'timeline.json');
const voice = process.argv[3] || path.join(HERE, 'voice.wav');
const outp = process.argv[4] || path.join(HERE, 'EBO_TECH_Reel_45s.mp4');
const FFMPEG = process.env.FFMPEG || 'ffmpeg';
(async () => {
  const TL = JSON.parse(fs.readFileSync(tl, 'utf8'));
  const b = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME } : {});
  const p = await b.newPage({ viewport: { width: 540, height: 960 } });
  p.on('pageerror', e => console.log('pageerror:', e.message));
  await p.goto('file://' + path.join(HERE, process.env.PAGE || 'anim.html').replace(/\\/g, '/'));
  await p.evaluate(tl => { window.TL = tl; }, TL);
  const n = Math.ceil(TL.total * FPS);
  const args = ['-loglevel', 'error', '-y', '-f', 'image2pipe', '-framerate', String(FPS), '-c:v', 'mjpeg', '-i', '-'];
  if (fs.existsSync(voice)) args.push('-i', voice, '-c:a', 'aac', '-b:a', '192k', '-ar', '48000');
  args.push('-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-pix_fmt', 'yuv420p', '-r', String(FPS), '-movflags', '+faststart', '-shortest', outp);
  const ff = spawn(FFMPEG, args, { stdio: ['pipe', 'inherit', 'inherit'] });
  for (let i = 0; i < n; i++) {
    const d = await p.evaluate(t => { window.render(t); return window.frameData(); }, i / FPS);
    const buf = Buffer.from(d.split(',')[1], 'base64');
    if (!ff.stdin.write(buf)) await new Promise(r => ff.stdin.once('drain', r));
    if (i % 150 === 0) console.log(`frame ${i}/${n}`);
  }
  ff.stdin.end(); await new Promise(r => ff.on('close', r)); await b.close();
  console.log('OK', outp);
})();
