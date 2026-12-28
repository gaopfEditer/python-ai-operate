# coding=utf-8
"""
发布模块核心功能
用于将创作的内容发布到各个平台
"""

import logging
import random
import re
import sys
import time
import yaml
from pathlib import Path
from typing import Dict, List, Optional

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# 配置日志
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def load_publish_config() -> Dict:
    """加载发布配置"""
    config_path = project_root / "config" / "config.yaml"
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        return config.get('publish', {})
    except Exception as e:
        logger.error(f"加载发布配置失败: {e}")
        return {}


def get_platform_config(platform_id: str) -> Optional[Dict]:
    """获取指定平台的配置"""
    config = load_publish_config()
    platforms = config.get('platforms', [])
    for platform in platforms:
        if platform.get('id') == platform_id:
            return platform
    return None


def publish_content(
    content: dict,
    platform_ids: Optional[List[str]] = None,
    tags: Optional[str] = None,
    use_cdp: bool = False,
    debugger_url: Optional[str] = None,
    media_paths: Optional[List[str]] = None,
    submit: bool = True,
    job_id: Optional[str] = None,
) -> Dict:
    """
    发布内容到指定平台

    Args:
        content: 内容字典，包含 title / content；社交平台可无 title
        platform_ids: 平台ID列表，如果为None则使用配置的默认平台
        tags: 标签（可选，逗号分隔）
        use_cdp: 是否复用已启动的 Chrome CDP 调试会话
        debugger_url: CDP 地址，如 127.0.0.1:9222；为空则读配置
        media_paths: 本地图片/视频绝对路径列表
        submit: False 时只填内容不点发布（干跑）
    """
    config = load_publish_config()

    if not config.get('enable', True):
        return {
            'success': False,
            'error': '发布功能未启用',
            'results': []
        }

    if platform_ids is None:
        default_platforms = config.get('default_platforms', '')
        if default_platforms:
            platform_ids = [p.strip() for p in default_platforms.split(',') if p.strip()]
        else:
            return {
                'success': False,
                'error': '未指定发布平台',
                'results': []
            }

    from public.platforms.cdp_common import PublishAborted, publish_abort_requested
    from public import publish_log

    media = list(media_paths or content.get("media_paths") or [])
    results = []
    shared_driver = None
    aborted = False
    t0 = time.perf_counter()
    trace_job = str(job_id or content.get("job_id") or "").strip()
    try:
        from signals.trade_signal_publish import resolve_publish_signal_fields

        resolved = resolve_publish_signal_fields(content, job_id=trace_job)
        if isinstance(content, dict):
            for key, val in resolved.items():
                if val in (None, "") or key in ("channelName",):
                    continue
                if not str(content.get(key) or "").strip():
                    content[key] = val
    except Exception:
        pass
    content_ref = publish_log.content_ref_from_body(
        str(content.get("title") or ""),
        str(content.get("content") or content.get("text") or ""),
    )
    signal = publish_log.signal_fields_from_content(content)
    publish_log.log_run_start(
        platform_ids=platform_ids,
        debugger_url=str(debugger_url or ""),
        submit=submit,
        media_count=len(media),
        job_id=trace_job,
        content_ref=content_ref,
        channel=signal.get("channel") or "",
        symbol=signal.get("symbol") or "",
        direction=signal.get("direction") or "",
        card_id=signal.get("card_id") or "",
        card_opened_at=signal.get("card_opened_at") or "",
    )
    needs_cdp = use_cdp or any(
        (get_platform_config(pid) or {}).get("type")
        in ("x", "twitter", "binance_square", "okx", "bitget", "gate")
        for pid in platform_ids
    )
    if needs_cdp:
        from utils.crawl_cdp import resolve_publish_debugger_url

        debugger_url = resolve_publish_debugger_url(debugger_url)
    cdp_connect_error: Optional[str] = None
    _CDP_PLATFORM_TYPES = frozenset(
        ("x", "twitter", "binance_square", "binance", "square", "okx", "bitget", "gate")
    )
    if needs_cdp and debugger_url:
        try:
            from public.platforms.cdp_common import connect_cdp

            shared_driver = connect_cdp(debugger_url)
            publish_log.log_cdp_connect(ok=True, debugger_url=str(debugger_url))
        except Exception as e:
            from public.platforms.cdp_common import invalidate_cdp_driver

            cdp_connect_error = str(e)
            invalidate_cdp_driver(debugger_url)
            logger.warning("共享 CDP 连接失败，跳过各平台 CDP 发布: %s", e)
            publish_log.log_cdp_connect(
                ok=False,
                debugger_url=str(debugger_url),
                error=cdp_connect_error,
                exc_type=type(e).__name__,
            )
            shared_driver = None

    try:
        for idx, platform_id in enumerate(platform_ids, start=1):
            if publish_abort_requested():
                aborted = True
                break
            platform_config = get_platform_config(platform_id)
            if not platform_config:
                fail = {
                    'platform': platform_id,
                    'success': False,
                    'error': f'平台配置不存在: {platform_id}',
                    'elapsed_ms': 0,
                }
                publish_log.log_platform_result(
                    platform_id=platform_id,
                    platform_name=platform_id,
                    result=fail,
                    elapsed_ms=0,
                )
                results.append(fail)
                continue

            if not platform_config.get('enabled', True):
                fail = {
                    'platform': platform_id,
                    'success': False,
                    'error': f'平台未启用: {platform_id}',
                    'elapsed_ms': 0,
                }
                publish_log.log_platform_result(
                    platform_id=platform_id,
                    platform_name=platform_config.get('name', platform_id),
                    result=fail,
                    elapsed_ms=0,
                )
                results.append(fail)
                continue

            platform_type = (platform_config.get('type') or '').lower()
            platform_name = platform_config.get('name', platform_id)

            if platform_type in _CDP_PLATFORM_TYPES:
                from public.platforms.cdp_common import cdp_driver_alive, invalidate_cdp_driver

                if shared_driver is not None and not cdp_driver_alive(shared_driver):
                    cdp_connect_error = cdp_connect_error or "CDP 会话已断开"
                    invalidate_cdp_driver(debugger_url)
                    shared_driver = None
                if cdp_connect_error:
                    fail = {
                        'platform': platform_id,
                        'platform_name': platform_name,
                        'success': False,
                        'error': f'CDP 连接失败: {cdp_connect_error}',
                        'elapsed_ms': 0,
                        'steps': [],
                    }
                    publish_log.log_platform_result(
                        platform_id=platform_id,
                        platform_name=platform_name,
                        result=fail,
                        elapsed_ms=0,
                    )
                    results.append(fail)
                    continue

            logger.info(f"正在发布到平台: {platform_name} ({platform_id})")
            publish_log.log_platform_start(
                platform_id=platform_id,
                platform_name=platform_name,
                index=idx,
                total=len(platform_ids),
            )
            plat_t0 = time.perf_counter()
            pub_driver = shared_driver
            plat_exc: Optional[BaseException] = None
            try:
                if platform_type == 'typecho':
                    from public.platforms.typecho_publisher import TypechoPublisher

                    publisher = TypechoPublisher(
                        login_url=platform_config.get('login_url', ''),
                        write_url=platform_config.get('write_url', ''),
                        username=platform_config.get('username', ''),
                        password=platform_config.get('password', ''),
                        headless=config.get('headless', False),
                        debugger_url=debugger_url if use_cdp else None,
                    )
                    result = publisher.publish(
                        title=content.get('title', ''),
                        content=content.get('content', ''),
                        tags=tags or content.get('tags', '')
                    )
                    pub_driver = getattr(publisher, "driver", None) or pub_driver
                elif platform_type in ('x', 'twitter'):
                    from public.platforms.x_publisher import XPublisher

                    publisher = XPublisher(
                        debugger_url=debugger_url,
                        compose_url=platform_config.get(
                            'compose_url', 'https://x.com/compose/post'
                        ),
                        close_driver=False,
                    )
                    if shared_driver is not None:
                        publisher.driver = shared_driver
                    # 推特专用格式：只改发到 X 的正文与标题；交易所平台仍用原始正文
                    from public.platforms.x_post_format import format_x_post_text

                    _x_raw = content.get('content', '') or content.get('text', '')
                    _x_title = content.get('title', '') or ''
                    _x_ok = True
                    try:
                        _x_text = format_x_post_text(_x_raw, _x_title, content)
                    except Exception as _x_exc:  # noqa: BLE001
                        logger.warning("推特格式整理失败，沿用原文: %s", _x_exc)
                        _x_text = _x_raw
                        _x_ok = False
                    if _x_text != _x_raw:
                        logger.info("推特正文已按推特格式整理（%d -> %d 字）", len(_x_raw or ''), len(_x_text or ''))
                    result = publisher.publish(
                        text=_x_text,
                        media_paths=media,
                        submit=submit,
                        # 标题已并入推特正文（结算类）或对信号类无意义，避免 X 再把标题拼到首行
                        title='' if _x_ok else _x_title,
                    )
                    pub_driver = getattr(publisher, "driver", None) or pub_driver
                elif platform_type in ('binance_square', 'binance', 'square', 'okx', 'bitget', 'gate'):
                    from public.platforms.binance_square_publisher import (
                        BinanceSquarePublisher,
                    )

                    publisher = BinanceSquarePublisher(
                        debugger_url=debugger_url,
                        square_url=platform_config.get(
                            'square_url',
                            'https://www.binance.com/zh-CN/square',
                        ),
                        close_driver=False,
                        wait_sec=float(platform_config.get('wait_sec', 8) or 8),
                        media_upload_wait=float(
                            platform_config.get('media_upload_wait', 25) or 25
                        ),
                        platform_id=platform_id,
                        platform_name=platform_name,
                    )
                    if shared_driver is not None:
                        publisher.driver = shared_driver
                    result = publisher.publish(
                        text=content.get('content', '') or content.get('text', ''),
                        media_paths=media,
                        submit=submit,
                        title=content.get('title', ''),
                    )
                    pub_driver = getattr(publisher, "driver", None) or pub_driver
                else:
                    result = {
                        'success': False,
                        'error': f'不支持的平台类型: {platform_type}',
                    }
            except PublishAborted:
                elapsed_ms = int((time.perf_counter() - plat_t0) * 1000)
                fail = {
                    'platform': platform_id,
                    'platform_name': platform_name,
                    'success': False,
                    'error': '已终止',
                    'aborted': True,
                    'elapsed_ms': elapsed_ms,
                }
                publish_log.log_platform_result(
                    platform_id=platform_id,
                    platform_name=platform_name,
                    result=fail,
                    elapsed_ms=elapsed_ms,
                    driver=pub_driver,
                )
                results.append(fail)
                aborted = True
                break
            except Exception as e:
                plat_exc = e
                elapsed_ms = int((time.perf_counter() - plat_t0) * 1000)
                result = {
                    'platform': platform_id,
                    'platform_name': platform_name,
                    'success': False,
                    'error': str(e),
                    'exception_type': type(e).__name__,
                    'elapsed_ms': elapsed_ms,
                }
                publish_log.log_platform_result(
                    platform_id=platform_id,
                    platform_name=platform_name,
                    result=result,
                    elapsed_ms=elapsed_ms,
                    driver=pub_driver,
                    exc=e,
                )
                results.append(result)
                continue

            elapsed_ms = int((time.perf_counter() - plat_t0) * 1000)
            result['platform'] = platform_id
            result['platform_name'] = platform_name
            result['elapsed_ms'] = elapsed_ms
            ok = bool(result.get('success'))
            publish_log.log_platform_result(
                platform_id=platform_id,
                platform_name=platform_name,
                result=result,
                elapsed_ms=elapsed_ms,
                driver=pub_driver,
                exc=plat_exc,
            )
            logger.info(
                "CDP 发布%s · %s · %sms%s",
                "成功" if ok else "失败",
                platform_name,
                elapsed_ms,
                "" if ok else f" · {result.get('error') or ''}",
            )
            results.append(result)
    finally:
        # 不 quit 共享 driver，保留用户已登录的 Chrome
        shared_driver = None

    success_count = sum(1 for r in results if r.get('success', False))
    total_count = len(results)
    total_ms = int((time.perf_counter() - t0) * 1000)
    publish_log.log_run_end(
        success_count=success_count,
        total=total_count,
        elapsed_ms=total_ms,
        aborted=aborted,
    )
    logger.info(
        "CDP 发布结束 · 成功 %s/%s · 总耗时 %sms · 日志 output/publish_logs/",
        success_count,
        total_count,
        total_ms,
    )

    return {
        'success': success_count > 0 and not aborted,
        'total': total_count,
        'success_count': success_count,
        'elapsed_ms': total_ms,
        'results': results,
        'aborted': aborted,
    }


PUBLISH_RETRY_MAX = 0
PUBLISH_RETRY_WAIT_SEC = (180, 300)


def _failed_platform_ids(result: Dict) -> List[str]:
    out: List[str] = []
    for row in result.get("results") or []:
        if row.get("success"):
            continue
        pid = str(row.get("platform") or "").strip()
        if pid:
            out.append(pid)
    return out


def _merge_publish_results(base: Dict, nxt: Dict) -> Dict:
    order: List[str] = []
    by_id: Dict[str, Dict] = {}
    for row in (base.get("results") or []) + (nxt.get("results") or []):
        pid = str(row.get("platform") or "").strip()
        if not pid:
            continue
        if pid not in by_id:
            order.append(pid)
        by_id[pid] = row
    results = [by_id[p] for p in order]
    ok_n = sum(1 for r in results if r.get("success"))
    return {
        **base,
        "results": results,
        "total": len(results),
        "success_count": ok_n,
        "success": ok_n > 0,
        "media_paths": nxt.get("media_paths") or base.get("media_paths"),
    }


def publish_content_with_retry(
    content: Dict,
    platform_ids: Optional[List[str]] = None,
    tags: Optional[str] = None,
    use_cdp: bool = True,
    debugger_url: Optional[str] = None,
    media_paths: Optional[List[str]] = None,
    submit: bool = True,
    *,
    max_retries: int = PUBLISH_RETRY_MAX,
    job_id: Optional[str] = None,
) -> Dict:
    """发布失败后间隔 3–5 分钟重试，最多重试 max_retries 次（只重试失败平台）。"""
    from public.platforms.cdp_common import publish_abort_requested

    result = publish_content(
        content=content,
        platform_ids=platform_ids,
        tags=tags,
        use_cdp=use_cdp,
        debugger_url=debugger_url,
        media_paths=media_paths,
        submit=submit,
        job_id=job_id,
    )
    if not submit or result.get("aborted"):
        return result
    retries = max(0, int(max_retries or 0))
    for attempt in range(1, retries + 1):
        if publish_abort_requested():
            result["aborted"] = True
            break
        failed = _failed_platform_ids(result)
        if not failed:
            break
        wait_s = random.uniform(*PUBLISH_RETRY_WAIT_SEC)
        logger.warning(
            "发布失败 %s，%.0f 秒后第 %s/%s 次重试",
            ",".join(failed),
            wait_s,
            attempt,
            retries,
        )
        time.sleep(wait_s)
        nxt = publish_content(
            content=content,
            platform_ids=failed,
            tags=tags,
            use_cdp=use_cdp,
            debugger_url=debugger_url,
            media_paths=media_paths,
            submit=submit,
            job_id=job_id,
        )
        result = _merge_publish_results(result, nxt)
        result["retry_count"] = attempt
    return result


def list_platforms() -> List[Dict]:
    """列出所有可用的发布平台"""
    config = load_publish_config()
    platforms = config.get('platforms', [])
    return [
        {
            'id': p.get('id'),
            'name': p.get('name'),
            'enabled': p.get('enabled', True),
            'type': p.get('type')
        }
        for p in platforms
    ]


def main():
    """
    发布功能主入口
    """
    import argparse
    
    parser = argparse.ArgumentParser(description='TrendRadar 发布模块')
    parser.add_argument('--file', type=str, help='文章文件路径（Markdown格式）')
    parser.add_argument('--title', type=str, help='文章标题')
    parser.add_argument('--content', type=str, help='文章内容')
    parser.add_argument('--platforms', type=str, help='平台ID列表，用逗号分隔（如：x,binance_square）')
    parser.add_argument('--tags', type=str, help='标签，用逗号分隔')
    parser.add_argument('--media', type=str, action='append', default=[], help='媒体路径，可多次指定')
    parser.add_argument('--cdp', type=str, default='', help='CDP 地址，如 127.0.0.1:9222')
    parser.add_argument('--dry-run', action='store_true', help='只填内容不点发布')
    parser.add_argument('--list', action='store_true', help='列出所有可用平台')
    
    args = parser.parse_args()
    
    print("=" * 60)
    print("TrendRadar 发布模块")
    print("=" * 60)
    
    # 列出平台
    if args.list:
        print("\n可用发布平台：")
        platforms = list_platforms()
        for p in platforms:
            status = "已启用" if p['enabled'] else "已禁用"
            print(f"  • {p['name']} ({p['id']}) - {status}")
        print("\n")
        return
    
    # 准备内容
    content = {}
    
    if args.file:
        # 从文件读取
        file_path = Path(args.file)
        if not file_path.exists():
            print(f"\n[错误] 文件不存在: {args.file}\n")
            return
        
        with open(file_path, 'r', encoding='utf-8') as f:
            file_content = f.read()
        
        # 尝试解析Markdown，提取标题和内容
        lines = file_content.split('\n')
        if lines[0].startswith('#'):
            content['title'] = lines[0].lstrip('#').strip()
            content['content'] = '\n'.join(lines[1:]).strip()
        else:
            content['title'] = file_path.stem
            content['content'] = file_content
    elif args.title or args.content:
        content['title'] = args.title or ''
        content['content'] = args.content or ''
    elif args.media:
        content['title'] = ''
        content['content'] = ''
    else:
        print("\n[错误] 请提供正文/媒体（--file 或 --content / --media）\n")
        parser.print_help()
        return

    platform_ids = None
    if args.platforms:
        platform_ids = [p.strip() for p in args.platforms.split(',') if p.strip()]

    media = []
    for m in args.media or []:
        media.extend([p.strip() for p in re.split(r'[,;\n]+', m) if p.strip()])

    print(f"\n正在发布: {content.get('title') or '(无标题)'}")
    print("=" * 60)

    result = publish_content(
        content=content,
        platform_ids=platform_ids,
        tags=args.tags,
        use_cdp=bool(args.cdp) or True,
        debugger_url=args.cdp or None,
        media_paths=media,
        submit=not args.dry_run,
    )
    
    # 显示结果
    print("\n发布结果：")
    print("=" * 60)
    print(f"总计: {result['total']} 个平台")
    print(f"成功: {result['success_count']} 个")
    print(f"失败: {result['total'] - result['success_count']} 个")
    print("\n详细信息：")
    
    for r in result['results']:
        platform_name = r.get('platform_name', r.get('platform', '未知'))
        if r.get('success'):
            print(f"  ✓ {platform_name}: 发布成功")
            if r.get('url'):
                print(f"    文章链接: {r['url']}")
        else:
            print(f"  ✗ {platform_name}: 发布失败")
            if r.get('error'):
                print(f"    错误: {r['error']}")
    
    print("\n")


if __name__ == "__main__":
    main()

