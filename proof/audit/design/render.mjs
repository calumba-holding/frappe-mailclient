// Copied into an isolated Vite project by trial.py. Only authentication and platform I/O are fake.
import { writeFileSync } from "node:fs";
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
  for (const [width, height] of [[1280,800],[390,844],[320,480]]) {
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
      await page.screenshot({path:"../" + name + ".png", animations:"disabled", caret:"hide"});
    };
    async function measure(state) {
      const stats = await page.evaluate(() => {
        const controls = [...document.querySelectorAll("button,input")].filter(el=>el.getClientRects().length);
        const overflow = document.documentElement.scrollWidth > innerWidth + 1;
        const boxes = controls.map(el => {
          el.scrollIntoView({block:"center",inline:"nearest",behavior:"instant"});
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
          return {width:r.width,height:r.height,reachable:r.left>=-1 && r.right<=innerWidth+1 &&
            r.top>=-1 && r.bottom<=innerHeight+1 && el.contains(hit)};
        });
        return {overflow,boxes};
      });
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
      check(stage,false,width+" "+error.message.split("\n")[0]);
      if (stage==="credentials") point.verification=false;
    }
    await page.close();
  }
} finally {
  await browser.close();
}
if (result.sizes.length!==6) point.layout=point.touch=false;
writeFileSync("../metrics.json",JSON.stringify({...result,point}));
