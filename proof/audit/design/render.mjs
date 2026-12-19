// Copied into an isolated Vite project by trial.py. Only authentication and platform I/O are fake.
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { createRequire } from "node:module";

import { chromium } from "@playwright/test";
const local = createRequire(resolve("package.json"));
const { build } = await import(local.resolve("vite"));
const { default: vue } = await import(local.resolve("@vitejs/plugin-vue"));

const servers = ["team.example.com", "frappe.northwind.example.com",
  "european-distribution-and-logistics-operations.example.org", "accounts.acme.example"];
const prompt = "Enter the six-digit verification code sent to your email.";
writeFileSync("index.html", '<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1"><div id="app"></div><script type="module" src="/src/main.js"></script>');
writeFileSync("src/platform/index.ts", `
export { normalizeServerUrl } from "./types";
export const getPlatform = () => ({ getSavedServerUrl: async () => null });
`);
writeFileSync("src/store.js", `
window.calls = [];
export const useMailStore = () => ({
  serverUrl: "", recentServerUrls: ${JSON.stringify(servers)}, isNativeMac: true,
  connectAndLogin: (url, body) => new Promise(resolve => {
    window.calls.push({url, body});
    window.answer = () => resolve({status:"two_factor_required",tmpId:"ticket",prompt:${JSON.stringify(prompt)}});
  })
});
`);
writeFileSync("src/main.js", `
import "@fontsource-variable/inter/wght.css";
import { createApp } from "vue";
import Login from "./Login.vue";
import "./index.css";
createApp(Login).mount("#app");
`);
await build({configFile:false, logLevel:"error", plugins:[vue()], resolve:{
  alias:{"@/stores/mail":resolve("src/store.js"), "@":resolve("src")}
}});
const browser = await chromium.launch();
const result = { chromium: browser.version(), errors: [], sizes: [] };
const point = { credentials:true, verification:true, layout:true, touch:true };
function check(key, ok, reason) {
  if (!ok) {
    point[key] = false;
    result.errors.push(reason);
  }
}
try {
  const stress = process.argv.includes("--stress");
  const viewports = stress ? [[960,620],[320,480]] : [[1280,800],[390,844],[320,480]];
  const clipped = [];
  for (const [width, height] of viewports) {
    const page = await browser.newPage({viewport:{width,height}, reducedMotion:"reduce"});
    page.setDefaultTimeout(1800);
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.origin !== "http://local.test") return route.abort();
      return route.fulfill({ path:resolve("dist", "." + (url.pathname === "/" ? "/index.html" : url.pathname)) });
    });
    const field = name => page.getByTestId("desktop-" + name);
    const server = field("server-input"), user = field("username-input");
    const submit = field("login-submit"), otp = field("otp-input");
    const back = page.getByRole("button",{name:/back/i});
    const capture = async name => {
      await page.evaluate(() => {
        for (const element of document.querySelectorAll("*")) element.scrollTop = 0;
      });
      const snap = () => page.screenshot({path:"../" + name + ".png", animations:"disabled", caret:"hide"});
      const actual = await snap();
      const ref = "../expected-" + name + ".png";
      if (!existsSync(ref)) return;
      const expected = readFileSync(ref);
      if (expected.equals(actual)) return;
      // Skia occasionally rounds shadow pixels differently on the same host.
      const compare = frame => page.evaluate(async images => {
        const [before, after] = await Promise.all(images.map(async data => {
          const image = new Image();
          image.src = "data:image/png;base64," + data;
          await image.decode();
          const canvas = document.createElement("canvas");
          canvas.width = image.width;
          canvas.height = image.height;
          const ctx = canvas.getContext("2d");
          ctx.drawImage(image, 0, 0);
          return ctx.getImageData(0, 0, canvas.width, canvas.height);
        }));
        if (before.width !== after.width || before.height !== after.height) throw Error("Image dimensions changed");
        let channels = 0, max = 0;
        for (let i=0; i<before.data.length; i++) {
          const diff = Math.abs(before.data[i] - after.data[i]);
          if (diff) channels++;
          max = Math.max(max, diff);
        }
        return {channels, max};
      }, [expected, frame].map(buffer => buffer.toString("base64")));
      let delta = await compare(actual);
      // The validation alert moves the clicked button. Check both hover states in replays.
      if (delta.max > 1 && name === "phone") {
        const box = await submit.boundingBox();
        for (const [x,y] of [[0,0],[box.x + box.width/2, box.y + box.height/2]]) {
          if (y >= height) continue;
          await page.mouse.move(x, y);
          await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
          delta = await compare(await snap());
          if (delta.max <= 1) break;
        }
      }
      console.log(ref, delta);
      if (delta.max > 1) throw Error("Screenshot changed " + ref);
    };
    async function measure(state) {
      const stats = await page.evaluate(comparison => {
        const controls = [...document.querySelectorAll(comparison ? "button,input,textarea" : "button,input")].filter(el => {
          if (!el.getClientRects().length) return false;
          if (!comparison) return true;
          const style = getComputedStyle(el);
          // A screen-reader-only field may have a 1px box with a zero-area clip.
          return style.visibility === "visible" && style.clip !== "rect(0px, 0px, 0px, 0px)";
        });
        const overflow = document.documentElement.scrollWidth > innerWidth + 1;
        const boxes = controls.map(el => {
          el.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"});
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
          return {width:r.width,height:r.height,reachable:r.left>=-1 && r.right<=innerWidth+1 &&
            r.top>=-1 && r.bottom<=innerHeight+1 && ((comparison && el.disabled) || el.contains(hit))};
        });
        return {overflow,boxes};
      }, process.argv.includes("--comparison"));
      const {boxes,overflow} = stats;
      const min = Math.min(...boxes.flatMap(b=>[b.height,b.width]));
      result.sizes.push({width,state,min,overflow,controls:boxes.length});
      check("layout", boxes.length>0 && !overflow && boxes.every(b=>b.reachable), width+" "+state+" overflow or unreachable");
      if (width<768) check("touch", boxes.length>0 && min>=44, width+" "+state+" small target");
    }
    let stage = "credentials";
    try {
      await page.goto("http://local.test/");
      await server.waitFor();
      await page.evaluate(()=>document.fonts.ready);
      if (stress) {
        // Unscored follow-up. A disabled field can hide the portion distinguishing two hosts.
        const host = servers[2];
        await page.getByRole("button").filter({hasText:host}).click();
        await user.fill("alex");
        await field("password-input").fill("example");
        await submit.click();
        await page.evaluate(()=>window.answer());
        await otp.waitFor();
        await server.scrollIntoViewIfNeeded();
        const fits = await server.evaluate((el, host) => {
          if (!el.disabled || el.value !== "https://" + host) return false;
          if (el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1) return true;
          return [...document.querySelectorAll("body *")].some(node =>
            node.childElementCount === 0 && node.innerText?.includes(host) &&
            node.clientWidth > 0 && node.scrollWidth <= node.clientWidth + 1 &&
            node.scrollHeight <= node.clientHeight + 1);
        }, host);
        if (!fits) clipped.push(width);
        await page.close();
        continue;
      }
      if (width===1280) await capture("desktop");
      await submit.click();
      check("credentials",await field("login-error").isVisible() && await page.evaluate(()=>!window.calls.length),"invalid form");
      if (width===390) await capture("phone");
      await measure("credentials");
      for (const host of servers) {
        const choice = page.getByRole("button").filter({hasText:host});
        await choice.click();
        check("credentials",await server.inputValue()==="https://"+host, "selection "+host);
      }
      const login = async () => {
        await user.fill("alex"); await field("password-input").fill("example");
        await field("password-input").press("Enter");
        const call = await page.evaluate(()=>window.calls.at(-1));
        check("credentials",call?.url==="https://"+servers.at(-1) && call.body.usr==="alex" &&
          call.body.pwd==="example" && await submit.isDisabled(), "keyboard submit or pending");
        await page.evaluate(()=>window.answer());
        await otp.waitFor();
      };
      await login();
      stage="verification";
      if (width===320) await capture("verify");
      await measure("verification");
      check(stage,await server.isDisabled() && await page.getByText(prompt).isVisible(),"locked server or prompt");
      await back.click();
      check(stage,await user.isVisible() && await server.isEnabled(),"back");
      await login();
      await otp.fill("042190"); await submit.click();
      const last = await page.evaluate(()=>window.calls.at(-1).body);
      check(stage,last.tmpId==="ticket" && last.otp==="042190","verification payload");
    } catch (error) {
      if (stress) throw error;
      check(stage,false,width+" "+error.message.split("\n")[0]);
      if (stage==="credentials") point.verification=false;
    }
    await page.close();
  }
  if (stress) writeFileSync("../clipped.json", JSON.stringify(clipped));
} finally {
  await browser.close();
}
if (!process.argv.includes("--stress")) {
  if (result.sizes.length!==6) point.layout=point.touch=false;
  writeFileSync("../metrics.json",JSON.stringify({...result,point}));
}
