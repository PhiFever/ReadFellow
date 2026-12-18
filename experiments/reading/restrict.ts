// pi 只允许直接调用临时目录里的 ./rf。禁止拼接、重定向和 shell 展开。
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

export default function restrict(pi: ExtensionAPI) {
  pi.on("tool_call", (event) => {
    if (event.toolName === "bash") {
      const command = String(event.input.command).trim();
      if (
        /^\.\/rf (find|read|toc)( +[\p{L}\p{N}_.:,，。、？！“”-]+| +'[^'\r\n]+'| +"[^"$`\\!\r\n]+")*$/u.test(
          command,
        )
      ) {
        return;
      }
    }
    return {
      block: true,
      reason:
        "命令被拒：只能直接执行一条 ./rf find、read 或 toc 命令。当前目录就是 ./rf 所在目录，不要加 cd、管道、重定向或其他命令。",
    };
  });
}
