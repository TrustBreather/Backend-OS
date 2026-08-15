import re

with open('DeepSeekWeb2API/src/deepseekClient.js', 'r', encoding='utf-8') as f:
    code = f.read()

# Add import
code = code.replace(
    "import { chromium } from 'playwright';", 
    "import { chromium } from 'playwright';\nimport { AsyncLocalStorage } from 'node:async_hooks';"
)

# Add AsyncLocalStorage instance
code = code.replace(
    "const VISION_BUTTON_NAMES = /image recognition|vision/i;", 
    "const VISION_BUTTON_NAMES = /image recognition|vision/i;\n\nconst asyncLocalStorage = new AsyncLocalStorage();"
)

# Add getters/setters to class
code = re.sub(
    r'export class DeepSeekClient \{\n  constructor\(config\) \{\n    this\.config = config;\n    this\.context = null;\n    this\.page = null;\n    this\.cdp = null;\n  \}',
    '''export class DeepSeekClient {
  constructor(config) {
    this.config = config;
    this.context = null;
    this._page = null;
    this._cdp = null;
  }

  get page() {
    return asyncLocalStorage.getStore()?.page || this._page;
  }
  set page(val) {
    this._page = val;
  }
  get cdp() {
    return asyncLocalStorage.getStore()?.cdp || this._cdp;
  }
  set cdp(val) {
    this._cdp = val;
  }''', code)

# Update generate()
generate_regex = re.compile(r'async generate\(\{ prompt, imagePaths, model, onDelta, chatId \}\) \{(.*?)(    const match = page\.url\(\)\.match\(/\\/a\\/chat\\/s\\/\(\.\+\)/\);\n    if \(match\) \{\n      result\.chatId = match\[1\];\n    \}\n\n    return result;\n  \})', re.DOTALL)

def repl(m):
    body = m.group(1)
    end_part = m.group(2)
    
    # In body, replace `const page = this.page;` with nothing
    body = body.replace('const page = this.page;', '')
    
    new_generate = '''async generate({ prompt, imagePaths, model, onDelta, chatId }) {
    await this.ensureStarted();
    const page = await this.context.newPage();
    page.setDefaultTimeout(30000);
    page.setDefaultNavigationTimeout(60000);
    const cdp = await this.context.newCDPSession(page).catch(() => null);
    await cdp?.send('Network.enable').catch(() => {});

    return asyncLocalStorage.run({ page, cdp }, async () => {
      try {''' + body + end_part.replace('return result;\n  }', 'return result;\n      } finally {\n        await page.close().catch(() => {});\n      }\n    });\n  }')
    return new_generate

code = generate_regex.sub(repl, code)

# Update login() as well to use its own temporary page
login_regex = re.compile(r'async login\(\) \{(.*?)\}', re.DOTALL)
def login_repl(m):
    return '''async login() {
    await this.ensureStarted();
    const page = await this.context.newPage();
    try {
      await page.goto(this.config.targetUrl, { waitUntil: 'domcontentloaded' });
      logger.info('login mode: finish login in the opened browser, then press Ctrl+C here');
      await new Promise(() => { });
    } finally {
      await page.close().catch(() => {});
    }
  }'''
code = login_regex.sub(login_repl, code)

with open('DeepSeekWeb2API/src/deepseekClient.js', 'w', encoding='utf-8') as f:
    f.write(code)
print('Refactor completed')
