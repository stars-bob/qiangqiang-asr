#!/usr/bin/env python3
"""
锵锵三人行字幕下载 - Groq API 版本
=====================================
使用 Groq 云端 Whisper API，速度超快，质量和大模型一样
=====================================
"""

import os
import subprocess
import json
import re
import time
from datetime import datetime
from collections import defaultdict

# ============ 配置 ============
CONFIG = {
    'output_dir': 'qiangqiang_subtitles',
    'audio_quality': '64K',
    'min_duration': 1200,
    'retry_count': 3,
    'log_file': 'download.log',
    
    # Groq API 配置
    'groq_api_key': os.getenv('GROQ_API_KEY', ''),  # 从环境变量读取
    'groq_model': 'whisper-large-v3',  # 最好质量的模型
    'groq_api_url': 'https://api.groq.com/openai/v1/audio/transcriptions',
}

# ============ 日志 ============
def log(msg, level='INFO'):
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f"[{timestamp}] [{level}] {msg}"
    print(line)
    with open(CONFIG['log_file'], 'a', encoding='utf-8') as f:
        f.write(line + '\n')

# ============ 工具函数 ============
def extract_date(title):
    """从标题中提取日期"""
    patterns = [
        (r'(20\d{2})(\d{2})(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})-(\d{2})-(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})\s+(\d{2})\s+(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})年(\d{1,2})月(\d{1,2})日', lambda m: (m.group(1), m.group(2).zfill(2), m.group(3).zfill(2))),
    ]
    
    for pattern, extractor in patterns:
        match = re.search(pattern, title)
        if match:
            year, month, day = extractor(match)
            return f"{year}{month.zfill(2)}{day.zfill(2)}"
    return None

def is_full_version(title, duration):
    """判断是否为完整版"""
    if duration:
        try:
            if float(duration) < CONFIG['min_duration']:
                return False
        except:
            pass
    
    skip_keywords = ['片段', '切片', '精彩', '节选', '预告', '花絮', '剪辑', 'short']
    if any(kw in title.lower() for kw in skip_keywords):
        return False
    return True

def get_quality_score(title):
    """质量评分"""
    score = 0
    if any(x in title for x in ['超清', '高清', 'HD']):
        score += 20
    if '完整版' in title:
        score += 10
    return score

# ============ 视频搜索 ============
def search_videos(year, max_results=200):
    """搜索指定年份的视频"""
    log(f"🔍 搜索 {year} 年的视频...")
    
    search_terms = [
        f'锵锵三人行 {year}',
        f'锵锵三人行 {year} 完整版',
    ]
    
    all_videos = []
    seen_ids = set()
    
    for term in search_terms:
        cmd = [
            'yt-dlp',
            '--flat-playlist',
            '--print', '%(id)s|%(title)s|%(duration)s|%(uploader)s',
            f'ytsearch{max_results}:{term}'
        ]
        
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        
        for line in result.stdout.strip().split('\n'):
            if '|' not in line:
                continue
            parts = line.split('|')
            if len(parts) >= 4:
                vid = parts[0]
                if vid not in seen_ids:
                    seen_ids.add(vid)
                    all_videos.append({
                        'id': vid,
                        'title': parts[1],
                        'duration': parts[2] if parts[2] else '0',
                        'uploader': parts[3]
                    })
    
    log(f"✅ 找到 {len(all_videos)} 个唯一视频")
    return all_videos

def deduplicate_videos(videos):
    """按日期去重"""
    log("🧹 清洗和去重...")
    
    by_date = defaultdict(list)
    for v in videos:
        date = extract_date(v['title'])
        if date and is_full_version(v['title'], v['duration']):
            by_date[date].append(v)
    
    selected = []
    for date, candidates in sorted(by_date.items()):
        candidates.sort(key=lambda x: get_quality_score(x['title']), reverse=True)
        best = candidates[0]
        best['date'] = date
        selected.append(best)
    
    log(f"✅ 去重后剩余 {len(selected)} 个视频")
    return selected

# ============ 音频下载 ============
def download_audio(video_id, output_path):
    """下载音频"""
    cmd = [
        'yt-dlp',
        '-f', 'bestaudio/best',
        '--extract-audio',
        '--audio-format', 'mp3',
        '--audio-quality', CONFIG['audio_quality'],
        '--output', output_path,
        '--no-warnings',
        f'https://youtube.com/watch?v={video_id}'
    ]
    
    for attempt in range(CONFIG['retry_count']):
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode == 0:
            return True
        log(f"   下载重试 {attempt+1}/{CONFIG['retry_count']}", 'WARN')
        time.sleep(5)
    return False

# ============ Groq API 转录 ============
def transcribe_with_groq(audio_path, output_path):
    """使用 Groq API 转录"""
    import requests
    
    api_key = CONFIG['groq_api_key']
    if not api_key:
        log("❌ GROQ_API_KEY 未设置", 'ERROR')
        return False, 0
    
    headers = {
        'Authorization': f'Bearer {api_key}'
    }
    
    with open(audio_path, 'rb') as f:
        files = {
            'file': (os.path.basename(audio_path), f, 'audio/mpeg'),
        }
        data = {
            'model': CONFIG['groq_model'],
            'response_format': 'srt',
            'language': 'zh',
        }
        
        start = time.time()
        try:
            response = requests.post(
                CONFIG['groq_api_url'],
                headers=headers,
                files=files,
                data=data,
                timeout=300
            )
            elapsed = time.time() - start
            
            if response.status_code == 200:
                # 保存 SRT
                with open(output_path, 'w', encoding='utf-8') as out:
                    out.write(response.text)
                return True, elapsed
            else:
                log(f"   ❌ API 错误: {response.status_code} - {response.text[:200]}", 'ERROR')
                return False, elapsed
                
        except Exception as e:
            log(f"   ❌ 请求异常: {e}", 'ERROR')
            return False, 0

# ============ 主流程 ============
def process_single(video, year_dir):
    """处理单个视频"""
    video_id = video['id']
    date = video['date']
    
    srt_path = os.path.join(year_dir, f"{date}_锵锵三人行.srt")
    if os.path.exists(srt_path):
        log(f"[{date}] ⏭️  已存在，跳过")
        return True, 0, 0
    
    log(f"\n[{date}] {video['title'][:50]}...")
    
    # 下载音频
    audio_path = os.path.join(year_dir, f"{date}.mp3")
    log(f"   📥 下载音频...")
    
    if not download_audio(video_id, audio_path):
        log(f"   ❌ 下载失败", 'ERROR')
        return False, 0, 0
    
    audio_size = os.path.getsize(audio_path) / (1024*1024)
    duration_min = audio_size / 0.5  # 粗略估算时长（MB/分钟）
    log(f"   ✅ 音频: {audio_size:.1f}MB (~{duration_min:.0f}分钟)")
    
    # Groq API 转录
    log(f"   🎙️  Groq API 转录 ({CONFIG['groq_model']})...")
    success, transcribe_time = transcribe_with_groq(audio_path, srt_path)
    
    if not success:
        log(f"   ❌ 转录失败", 'ERROR')
        os.remove(audio_path)
        return False, audio_size, transcribe_time
    
    log(f"   ✅ 转录完成: {transcribe_time:.1f}秒")
    
    # 清理音频
    os.remove(audio_path)
    return True, audio_size, transcribe_time

def process_year(year):
    """处理一整年"""
    log(f"\n{'='*70}")
    log(f"📅 开始处理 {year} 年")
    log(f"{'='*70}")
    
    # 检查 API key
    if not CONFIG['groq_api_key']:
        log("❌ 错误: GROQ_API_KEY 环境变量未设置", 'ERROR')
        log("请设置: export GROQ_API_KEY='gsk_...'", 'ERROR')
        return
    
    year_dir = os.path.join(CONFIG['output_dir'], str(year))
    os.makedirs(year_dir, exist_ok=True)
    
    # 搜索
    videos = search_videos(year)
    videos = deduplicate_videos(videos)
    
    # 保存元数据
    with open(os.path.join(year_dir, 'metadata.json'), 'w', encoding='utf-8') as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)
    
    log(f"\n🚀 开始下载和转录，共 {len(videos)} 个视频")
    log(f"   模型: {CONFIG['groq_model']}")
    log(f"   预估费用: ~${len(videos) * 0.025:.2f} ({len(videos)} 集 × 25分钟 × $0.001/分钟)")
    
    # 处理
    success = skip = fail = 0
    total_size = total_time = 0
    
    for i, v in enumerate(videos, 1):
        ok, size, t = process_single(v, year_dir)
        if ok:
            if size == 0:
                skip += 1
            else:
                success += 1
                total_size += size
                total_time += t
        else:
            fail += 1
        
        if i % 5 == 0:
            log(f"   📊 进度: 成功{success} 跳过{skip} 失败{fail}")
    
    log(f"\n✅ {year} 年完成: 成功{success} 跳过{skip} 失败{fail}")
    if success > 0:
        log(f"   平均: {total_size/success:.1f}MB/集, {total_time/success:.1f}秒/集")

# ============ 入口 ============
if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('year', type=int)
    parser.add_argument('--api-key', help='Groq API Key (或设置 GROQ_API_KEY 环境变量)')
    args = parser.parse_args()
    
    if args.api_key:
        CONFIG['groq_api_key'] = args.api_key
    
    # 安装依赖
    try:
        import requests
    except ImportError:
        log("安装 requests...")
        subprocess.run(['pip', 'install', '-q', 'requests'], check=True)
        import requests
    
    process_year(args.year)
