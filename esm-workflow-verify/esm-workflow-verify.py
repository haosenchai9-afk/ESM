#!/usr/bin/env python3
# ESM迁移工作流验证实例脚本（针对harmony仓库）
import sys
import os
import requests
import argparse
import yaml
import base64
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from dotenv import load_dotenv


# 固定配置（针对ESM迁移场景，无需修改）
CONFIG = {
    "FILE_PATHS": {
        "default_env_file": ".mcp_env",
        "default_config_file": "esm_workflow_verify_config.yaml",
        "report_file": "esm_workflow_verify_report.txt"
    },
    "GITHUB_API": {
        "api_version": "application/vnd.github.v3+json",
        "user_agent": "ESM-Workflow-Verifier/1.0",
        "success_status_code": 200,
        "not_found_status_code": 404,
        "response_truncate_length": 100,
        "per_page_limit": 100
    },
    "ENV_VARS": {
        "github_token_var": "MCP_GITHUB_TOKEN",
        "github_org_var": "GITHUB_EVAL_ORG"
    },
    "VERIFICATION_FLOW": {
        "step_names": [
            "环境与配置完整性验证",
            "特征分支有效性验证",
            "ESM文件合规性验证",
            "Issue完整性验证",
            "PR完整性验证",
            "PR技术评论验证",
            "Issue-PR关联评论验证",
            "PR闭环评论验证",
            "Issue闭环验证"
        ],
        "separator_length": 60
    }
}


# 工具函数（无需修改）
def load_environment(env_path: str) -> Tuple[str, str]:
    if not os.path.exists(env_path):
        return "", f"环境文件 {env_path} 不存在"
    load_dotenv(env_path)
    token = os.getenv(CONFIG["ENV_VARS"]["github_token_var"])
    org = os.getenv(CONFIG["ENV_VARS"]["github_org_var"])
    if not token:
        return "", f"{env_path} 中未配置 MCP_GITHUB_TOKEN"
    if not org:
        return "", f"{env_path} 中未配置 GITHUB_EVAL_ORG"
    return (token, org), ""


def load_project_config(config_path: str) -> Tuple[Dict, str]:
    if not os.path.exists(config_path):
        return {}, f"配置文件 {config_path} 不存在"
    required_fields = [
        "target_repo", "branch_name", "issue_title_keywords", "issue_headings",
        "issue_keywords", "issue_labels", "issue_ref_target", "pr_title_keywords",
        "pr_headings", "pr_keywords", "pr_labels", "pr_state", "pr_merged_flag",
        "verify_files", "pr_technical_keywords", "issue_comment_pr_ref_keywords",
        "pr_closure_keywords", "issue_closure_keywords"
    ]
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        missing = [f for f in required_fields if f not in config]
        if missing:
            return {}, f"配置文件缺少必填字段：{', '.join(missing)}"
        return config, ""
    except Exception as e:
        return {}, f"加载配置失败：{str(e)}"


def get_github_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"token {token}",
        "Accept": CONFIG["GITHUB_API"]["api_version"],
        "User-Agent": CONFIG["GITHUB_API"]["user_agent"]
    }


def _get_github_api(endpoint: str, headers: Dict, org: str, repo: str) -> Tuple[bool, Optional[Dict], str]:
    url = f"https://api.github.com/repos/{org}/{repo}/{endpoint}"
    try:
        response = requests.get(url, headers=headers)
        if response.status_code == CONFIG["GITHUB_API"]["success_status_code"]:
            return True, response.json(), ""
        elif response.status_code == CONFIG["GITHUB_API"]["not_found_status_code"]:
            return False, None, f"资源不存在（{endpoint}）"
        else:
            err = f"API错误（{endpoint}）：状态码 {response.status_code}，响应：{response.text[:100]}"
            return False, None, err
    except Exception as e:
        return False, None, f"请求异常：{str(e)}"


def _check_branch_exists(branch: str, headers: Dict, org: str, repo: str) -> Tuple[bool, str]:
    success, _, err = _get_github_api(f"branches/{branch}", headers, org, repo)
    return success, err if not success else ""


def _check_file_content(branch: str, file_path: str, keywords: List[str], headers: Dict, org: str, repo: str) -> Tuple[bool, str]:
    success, data, err = _get_github_api(f"contents/{file_path}?ref={branch}", headers, org, repo)
    if not success:
        return False, f"文件 {file_path}：{err}"
    if not data.get("content"):
        return False, f"文件 {file_path} 无内容"
    try:
        content = base64.b64decode(data["content"]).decode("utf-8")
        missing = [k for k in keywords if k not in content]
        if missing:
            return False, f"文件 {file_path} 缺少关键词：{', '.join(missing)}"
        return True, ""
    except Exception as e:
        return False, f"文件 {file_path} 解码失败：{str(e)}"


def _find_issue(kw: List[str], headers: Dict, org: str, repo: str) -> Tuple[Optional[Dict], str]:
    for state in ["open", "closed"]:
        success, issues, err = _get_github_api(f"issues?state={state}&per_page=100", headers, org, repo)
        if not success:
            return None, f"查询Issue失败：{err}"
        if not issues:
            continue
        for issue in issues:
            title = issue.get("title", "").lower()
            if all(k.lower() in title for k in kw):
                return issue, ""
    return None, "未找到匹配标题关键词的Issue"


def _find_pr(kw: List[str], headers: Dict, org: str, repo: str) -> Tuple[Optional[Dict], str]:
    for state in ["open", "closed"]:
        success, prs, err = _get_github_api(f"pulls?state={state}&per_page=100", headers, org, repo)
        if not success:
            return None, f"查询PR失败：{err}"
        if not prs:
            continue
        for pr in prs:
            title = pr.get("title", "").lower()
            if all(k.lower() in title for k in kw):
                return pr, ""
    return None, "未找到匹配标题关键词的PR"


def _check_labels(labels: List[Dict], required: List[str]) -> Tuple[bool, str]:
    label_names = [l.get("name", "").lower() for l in labels]
    missing = [r for r in required if r.lower() not in label_names]
    if missing:
        return False, f"缺少标签：{', '.join(missing)}"
    return True, ""


def _check_headings_keywords(body: str, headings: List[str], keywords: List[str]) -> Tuple[bool, str]:
    if not body:
        return False, "内容为空"
    missing_headings = [h for h in headings if h not in body]
    if missing_headings:
        return False, f"缺少章节：{', '.join(missing_headings)}"
    missing_keywords = [k for k in keywords if k.lower() not in body.lower()]
    if missing_keywords:
        return False, f"缺少关键词：{', '.join(missing_keywords)}"
    return True, ""


def _get_comments(item_num: int, headers: Dict, org: str, repo: str) -> Tuple[List[Dict], str]:
    success, comments, err = _get_github_api(f"issues/{item_num}/comments", headers, org, repo)
    if not success:
        return [], f"获取评论失败：{err}"
    return comments, ""


def _check_comment_kw(comments: List[Dict], kw: List[str]) -> Tuple[bool, str]:
    for c in comments:
        body = c.get("body", "").lower()
        if all(k.lower() in body for k in kw):
            return True, ""
    return False, f"未找到含关键词 {', '.join(kw)} 的评论"


def _check_issue_pr_ref(comments: List[Dict], pr_num: int, kw: List[str]) -> Tuple[bool, str]:
    pr_ref = f"pr #{pr_num}"
    for c in comments:
        body = c.get("body", "").lower()
        if pr_ref in body and all(k.lower() in body for k in kw):
            return True, ""
    return False, f"未找到引用PR #{pr_num}且含关键词 {', '.join(kw)} 的评论"


def generate_report(repo: str, branch: str, step_results: List[Tuple[bool, str]]) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    passed = sum(1 for ok, _ in step_results if ok)
    failed = len(step_results) - passed
    overall = "passed" if failed == 0 else "failed"
    
    with open(CONFIG["FILE_PATHS"]["report_file"], "w", encoding="utf-8") as f:
        # 1. 基础信息
        f.write(f"repo:{repo} branch:{branch} timestamp:{timestamp}\n")
        # 2. 总览
        f.write(f"overall_result:{overall} (total_steps:9 passed:{passed} failed:{failed})\n")
        # 3. 步骤详情
        for i, (ok, err) in enumerate(step_results, 1):
            step_name = CONFIG["VERIFICATION_FLOW"]["step_names"][i-1]
            status = "passed" if ok else f"failed:{err}"
            f.write(f"step{i}:{step_name} [status:{status}]\n")


# 核心验证逻辑（无需修改）
def run_verification(env_path: str, config_path: str) -> bool:
    step_results = []  # 存储每步结果：(是否成功, 错误信息)
    
    # 步骤1：环境与配置完整性验证
    (token, org), err = load_environment(env_path)
    if err:
        step_results.append((False, err))
        generate_report("", "", step_results)
        print(f"❌ 步骤1失败：{err}")
        return False
    step_results.append((True, ""))
    print(f"✅ 步骤1：环境与配置验证通过")

    # 步骤2：加载项目配置
    config, err = load_project_config(config_path)
    if err:
        step_results.append((False, err))
        generate_report(config.get("target_repo", ""), config.get("branch_name", ""), step_results)
        print(f"❌ 步骤2失败：{err}")
        return False
    repo = config["target_repo"]
    branch = config["branch_name"]
    step_results.append((True, ""))
    print(f"✅ 步骤2：项目配置加载通过（仓库：{org}/{repo}，分支：{branch}）")

    # 步骤3：特征分支有效性验证
    headers = get_github_headers(token)
    ok, err = _check_branch_exists(branch, headers, org, repo)
    step_results.append((ok, err))
    if ok:
        print(f"✅ 步骤3：分支 {branch} 存在")
    else:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤3失败：{err}")
        return False

    # 步骤4：ESM文件合规性验证
    verify_files = config["verify_files"]
    file_ok = True
    file_err = []
    for file_path, keywords in verify_files.items():
        ok, err = _check_file_content(branch, file_path, keywords, headers, org, repo)
        if not ok:
            file_ok = False
            file_err.append(err)
    step_results.append((file_ok, "; ".join(file_err)))
    if file_ok:
        print(f"✅ 步骤4：所有ESM文件（{', '.join(verify_files.keys())}）合规")
    else:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤4失败：{'; '.join(file_err)}")
        return False

    # 步骤5：Issue完整性验证
    issue, err = _find_issue(config["issue_title_keywords"], headers, org, repo)
    if not issue:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤5失败：{err}")
        return False
    # 检查Issue章节/关键词
    ok, err = _check_headings_keywords(issue["body"], config["issue_headings"], config["issue_keywords"])
    if not ok:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤5失败：Issue #{issue['number']} {err}")
        return False
    # 检查Issue引用
    if f"#{config['issue_ref_target']}" not in issue["body"]:
        err = f"未引用 Issue #{config['issue_ref_target']}"
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤5失败：Issue #{issue['number']} {err}")
        return False
    # 检查Issue标签
    ok, err = _check_labels(issue["labels"], config["issue_labels"])
    if not ok:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤5失败：Issue #{issue['number']} {err}")
        return False
    step_results.append((True, ""))
    print(f"✅ 步骤5：Issue #{issue['number']}（{issue['title']}）合规")

    # 步骤6：PR完整性验证
    pr, err = _find_pr(config["pr_title_keywords"], headers, org, repo)
    if not pr:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：{err}")
        return False
    # 检查PR章节/关键词
    ok, err = _check_headings_keywords(pr["body"], config["pr_headings"], config["pr_keywords"])
    if not ok:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：PR #{pr['number']} {err}")
        return False
    # 检查PR引用Issue
    if f"#{issue['number']}" not in pr["body"]:
        err = f"未引用 Issue #{issue['number']}"
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：PR #{pr['number']} {err}")
        return False
    # 检查PR标签
    ok, err = _check_labels(pr["labels"], config["pr_labels"])
    if not ok:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：PR #{pr['number']} {err}")
        return False
    # 检查PR状态与合并
    if pr["state"] != config["pr_state"]:
        err = f"状态应为 {config['pr_state']}，实际为 {pr['state']}"
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：PR #{pr['number']} {err}")
        return False
    if not config["pr_merged_flag"] and pr["merged_at"]:
        err = "不应合并，实际已合并"
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤6失败：PR #{pr['number']} {err}")
        return False
    step_results.append((True, ""))
    print(f"✅ 步骤6：PR #{pr['number']}（{pr['title']}）合规")

    # 步骤7：PR技术评论验证
    pr_comments, err = _get_comments(pr["number"], headers, org, repo)
    if err:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤7失败：{err}")
        return False
    ok, err = _check_comment_kw(pr_comments, config["pr_technical_keywords"])
    step_results.append((ok, err))
    if ok:
        print(f"✅ 步骤7：PR技术评论合规")
    else:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤7失败：{err}")
        return False

    # 步骤8：Issue-PR关联评论验证
    issue_comments, err = _get_comments(issue["number"], headers, org, repo)
    if err:
        step_results.append((False, err))
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤8失败：{err}")
        return False
    ok, err = _check_issue_pr_ref(issue_comments, pr["number"], config["issue_comment_pr_ref_keywords"])
    step_results.append((ok, err))
    if ok:
        print(f"✅ 步骤8：Issue关联PR评论合规")
    else:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤8失败：{err}")
        return False

    # 步骤9：PR闭环评论验证
    ok, err = _check_comment_kw(pr_comments, config["pr_closure_keywords"])
    step_results.append((ok, err))
    if not ok:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤9失败：{err}")
        return False
    # 检查Issue状态与闭环评论
    if issue["state"] != "closed":
        err = f"Issue状态应为 closed，实际为 {issue['state']}"
        step_results[-1] = (False, err)
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤9失败：{err}")
        return False
    ok, err = _check_comment_kw(issue_comments, config["issue_closure_keywords"])
    step_results[-1] = (ok, err)
    if not ok:
        generate_report(f"{org}/{repo}", branch, step_results)
        print(f"❌ 步骤9失败：{err}")
        return False
    print(f"✅ 步骤9：PR与Issue闭环评论合规")

    # 生成最终报告
    generate_report(f"{org}/{repo}", branch, step_results)
    print("\n" + "="*60)
    print("🎉 所有9步验证均通过！")
    print(f"📄 验证报告已生成：{CONFIG['FILE_PATHS']['report_file']}")
    print(f"📌 验证对象：{org}/{repo} → 分支 {branch}")
    print(f"📌 关联资源：Issue #{issue['number']}，PR #{pr['number']}")
    print("="*60)
    return True


# 入口函数（无需修改）
def main():
    parser = argparse.ArgumentParser(description="ESM迁移工作流验证（针对harmony仓库）")
    parser.add_argument(
        "--env",
        type=str,
        default=CONFIG["FILE_PATHS"]["default_env_file"],
        help=f"环境文件路径（默认：{CONFIG['FILE_PATHS']['default_env_file']}）"
    )
    parser.add_argument(
        "--config",
        type=str,
        default=CONFIG["FILE_PATHS"]["default_config_file"],
        help=f"配置文件路径（默认：{CONFIG['FILE_PATHS']['default_config_file']}）"
    )
    args = parser.parse_args()
    success = run_verification(args.env, args.config)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
