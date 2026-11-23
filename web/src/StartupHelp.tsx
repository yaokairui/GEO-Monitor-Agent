export function StartupHelp({
  topic,
  demo,
}: {
  topic: "worker" | "fixed" | "exploration";
  demo?: boolean;
}) {
  if (demo === undefined) {
    return (
      <div className="startup-help">
        <p>
          正在确认工作空间。请在空间状态加载完成后查看
          {topic === "worker" ? "执行器恢复" : "题集发布"}
          指引；若状态未能恢复，请刷新页面或联系本机维护者。
        </p>
      </div>
    );
  }

  if (topic === "worker") {
    return (
      <div className="startup-help">
        <p>
          请让本机维护者恢复{demo ? "演示" : "正式"}
          空间的执行器，在线后再提交监测。
        </p>
        <details>
          <summary>查看执行器恢复步骤</summary>
          <ol>
            <li>
              先在“监测记录”核对待执行批次；恢复执行器后会处理已排队的监测。在运行工作台的电脑打开终端，进入项目根目录并激活项目虚拟环境。
            </li>
            <li>
              确认当前没有运行中的同库执行器，再在独立终端运行：
              <pre>
                <code>{`python scripts/workbench.py worker${demo ? " --demo" : ""}`}</code>
              </pre>
              默认数据库为{" "}
              <code>
                {demo ? "data/workbench-demo/geo.db" : "data/workbench/geo.db"}
              </code>
              。 若服务启动时指定了 <code>--database</code>
              ，必须给此命令添加相同参数和路径。
            </li>
            <li>
              保持该终端打开，返回工作台刷新页面，确认“执行器离线”提示消失。仍离线时，请维护者检查对应数据库旁的{" "}
              <code>worker.log</code> 和终端错误。
            </li>
          </ol>
          <p>
            正常情况下，工作台的 <code>serve</code>{" "}
            命令会自动启动执行器。完整启动说明见仓库内{" "}
            <code>docs/workbench-v2-operations.md</code>{" "}
            的“第一次正式使用”和“隔离演示”。
          </p>
        </details>
      </div>
    );
  }

  if (demo) {
    return (
      <div className="startup-help">
        <p>
          当前是隔离演示空间，模拟监测不会发布正式
          {topic === "fixed" ? "固定题集" : "探索题队列"}。
        </p>
        <details>
          <summary>查看正式使用准备</summary>
          <p>
            需要正式指标时，请联系题集维护者在正式空间准备并审核题目与版本，再由本机维护者完成发布维护。确认页面已进入正式空间后，刷新并选择对应品牌查看发布状态。
          </p>
          <p>
            启动与空间隔离说明见仓库内{" "}
            <code>docs/workbench-v2-operations.md</code>
            。不要将演示数据库改作正式数据库。
          </p>
        </details>
      </div>
    );
  }

  return (
    <div className="startup-help">
      <p>
        请联系题集维护者
        {topic === "fixed"
          ? "审核并发布固定题集与品牌别名版本"
          : "准备探索题队列，并交由项目维护者完成发布维护"}
        ；完成后返回此页刷新。
      </p>
      <details>
        <summary>
          {topic === "fixed"
            ? "查看固定题集准备与发布步骤"
            : "查看探索队列发布限制与维护位置"}
        </summary>
        {topic === "fixed" ? (
          <ol>
            <li>
              题集维护者先确认当前品牌的问题
              ID、题目版本、题型、适用平台及控制题配对，准备经审核的固定题集清单和品牌别名清单。
            </li>
            <li>
              本机维护者在项目根目录、已激活的项目虚拟环境中查看发布工具参数：
              <pre>
                <code>
                  python -m scripts.publish_discovery_metrics_release --help
                </code>
              </pre>
              工具支持固定题集 <code>geo_core</code> 与别名 <code>alias</code>
              ；指定品牌、新版本和审核后的清单先进行不带 <code>--write</code>{" "}
              的校验。实际写入需另行安排离线维护窗口，停止读取这些配置的服务后再发布。
            </li>
            <li>
              发布会维护 <code>config/discovery_metrics_registry.json</code>、
              <code>config/discovery_metrics_release_history.json</code> 和{" "}
              <code>config/discovery_metrics_releases/</code>{" "}
              中的不可变快照。字段与审核要求见{" "}
              <code>openspec/changes/discovery-baseline-metrics/design.md</code>
              。
            </li>
            <li>
              恢复工作台服务后，返回本页刷新并选择对应品牌。状态解除后仍需采集符合题目版本和运行条件的样本；发布本身不会生成监测结果。
            </li>
          </ol>
        ) : (
          <>
            <p>
              当前页面没有发布入口，现有发布脚本也只支持固定题集与别名，不支持探索队列。请勿使用固定题集发布命令代替探索发布。
            </p>
            <p>
              项目维护者需按{" "}
              <code>openspec/changes/discovery-baseline-metrics/design.md</code>{" "}
              的版本契约审核探索成员和队列版本，在离线维护窗口维护不可变快照、发布历史及注册表的{" "}
              <code>active_exploration_queue_version</code>
              ，并完成注册表校验。相关文件位于{" "}
              <code>config/discovery_metrics_releases/</code>、
              <code>config/discovery_metrics_release_history.json</code>、
              <code>config/discovery_metrics_registry.json</code>。
            </p>
            <p>
              在项目维护者确认发布有效并恢复服务后，返回本页刷新、选择对应品牌。普通监测不会解除“未发布”；发布后仍需符合队列版本的有效样本。
            </p>
          </>
        )}
      </details>
    </div>
  );
}
