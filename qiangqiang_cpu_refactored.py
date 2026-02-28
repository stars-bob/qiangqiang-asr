#!/usr/bin/env python3
"""
锵锵三人行字幕下载 - 重构版本
================================
使用面向对象设计，更好的类型安全和可测试性
"""

from __future__ import annotations
import os
import subprocess
import json
import re
import time
import logging
from dataclasses import dataclass, field, asdict
from datetime import datetime
from collections import defaultdict
from typing import Optional, List, Dict, Tuple, Callable
from pathlib import Path
from faster_whisper import WhisperModel


# ============ 配置类 ============

@dataclass
class WhisperConfig:
    """Whisper 模型配置"""
    model_size: str = 'medium'
    device: str = 'cpu'
    compute_type: str = 'int8'
    beam_size: int = 5
    best_of: int = 5


@dataclass
class DownloadConfig:
    """下载配置"""
    output_dir: str = 'qiangqiang_subtitles'
    audio_quality: str = '64K'
    min_duration: int = 1200
    retry_count: int = 3
    log_file: str = 'download.log'
    whisper: WhisperConfig = field(default_factory=WhisperConfig)


# ============ 数据模型 ============

@dataclass
class VideoInfo:
    """视频信息"""
    id: str
    title: str
    duration: str
    uploader: str
    date: Optional[str] = None
    quality_score: int = 0
    
    @property
    def duration_seconds(self) -> Optional[float]:
        """获取时长（秒）"""
        try:
            return float(self.duration) if self.duration else None
        except (ValueError, TypeError):
            return None
    
    def is_full_version(self, min_duration: int) -> bool:
        """判断是否为完整版"""
        # 检查时长
        if self.duration_seconds is not None:
            if self.duration_seconds < min_duration:
                return False
        
        # 检查关键词
        skip_keywords = ['片段', '切片', '精彩', '节选', '预告', '花絮', '剪辑', 'short']
        if any(kw in self.title.lower() for kw in skip_keywords):
            return False
        return True
    
    def calculate_quality_score(self) -> int:
        """计算质量评分"""
        score = 0
        if any(x in self.title for x in ['超清', '高清', 'HD']):
            score += 20
        if '完整版' in self.title:
            score += 10
        return score


@dataclass
class ProcessingResult:
    """处理结果"""
    success: bool
    skipped: bool = False
    audio_size_mb: float = 0.0
    transcribe_time: float = 0.0
    error_message: Optional[str] = None


# ============ 日志管理 ============

class LogManager:
    """日志管理器"""
    
    def __init__(self, log_file: str):
        self.log_file = log_file
        self._setup_logging()
    
    def _setup_logging(self) -> None:
        """配置日志"""
        self.logger = logging.getLogger("qiangqiang")
        self.logger.setLevel(logging.DEBUG)
        
        # 清除已有处理器
        self.logger.handlers.clear()
        
        # 文件处理器
        fh = logging.FileHandler(self.log_file, encoding='utf-8')
        fh.setLevel(logging.DEBUG)
        
        # 控制台处理器
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        
        # 格式化
        formatter = logging.Formatter(
            '[%(asctime)s] [%(levelname)s] %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        fh.setFormatter(formatter)
        ch.setFormatter(formatter)
        
        self.logger.addHandler(fh)
        self.logger.addHandler(ch)
    
    def info(self, msg: str) -> None:
        self.logger.info(msg)
    
    def warning(self, msg: str) -> None:
        self.logger.warning(msg)
    
    def error(self, msg: str) -> None:
        self.logger.error(msg)


# ============ 模型管理器（单例） ============

class ModelManager:
    """Whisper 模型管理器（单例模式）"""
    _instance: Optional[ModelManager] = None
    _model: Optional[WhisperModel] = None
    _current_model_size: Optional[str] = None
    
    def __new__(cls, config: WhisperConfig, logger: LogManager) -> ModelManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    
    def __init__(self, config: WhisperConfig, logger: LogManager):
        # 检查是否需要重新加载模型（配置变更时）
        need_reload = (
            not hasattr(self, '_initialized') or
            self._current_model_size != config.model_size
        )
        
        self.config = config
        self.logger = logger
        
        if need_reload and self._model is not None:
            self.logger.info(f"🔄 模型配置变更: {self._current_model_size} → {config.model_size}")
            self._model = None  # 强制重新加载
        
        self._current_model_size = config.model_size
        self._initialized = True
    
    def get_model(self) -> WhisperModel:
        """获取或初始化模型"""
        if self._model is None:
            self.logger.info(f"🔄 加载 Whisper 模型: {self.config.model_size}...")
            self._model = WhisperModel(
                self.config.model_size,
                device=self.config.device,
                compute_type=self.config.compute_type,
            )
            self.logger.info("✅ 模型加载完成")
        return self._model


# ============ 工具类 ============

class DateExtractor:
    """日期提取器"""
    
    PATTERNS: List[Tuple[str, Callable]] = [
        (r'(20\d{2})(\d{2})(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})-(\d{2})-(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})\s+(\d{2})\s+(\d{2})', lambda m: (m.group(1), m.group(2), m.group(3))),
        (r'(20\d{2})年(\d{1,2})月(\d{1,2})日', lambda m: (m.group(1), m.group(2).zfill(2), m.group(3).zfill(2))),
    ]
    
    @classmethod
    def extract(cls, title: str) -> Optional[str]:
        """从标题中提取日期"""
        for pattern, extractor in cls.PATTERNS:
            match = re.search(pattern, title)
            if match:
                year, month, day = extractor(match)
                return f"{year}{month.zfill(2)}{day.zfill(2)}"
        return None


# ============ 视频处理器 ============

class VideoSearcher:
    """视频搜索器"""
    
    def __init__(self, logger: LogManager):
        self.logger = logger
    
    def search(self, year: int, max_results: int = 200) -> List[VideoInfo]:
        """搜索指定年份的视频"""
        self.logger.info(f"🔍 搜索 {year} 年的视频...")
        
        search_terms = [
            f'锵锵三人行 {year}',
            f'锵锵三人行 {year} 完整版',
        ]
        
        all_videos: List[VideoInfo] = []
        seen_ids: set = set()
        
        for term in search_terms:
            videos = self._search_single_term(term, max_results)
            for video in videos:
                if video.id not in seen_ids:
                    seen_ids.add(video.id)
                    all_videos.append(video)
        
        self.logger.info(f"✅ 找到 {len(all_videos)} 个唯一视频")
        return all_videos
    
    def _search_single_term(self, term: str, max_results: int) -> List[VideoInfo]:
        """搜索单个关键词"""
        cmd = [
            'yt-dlp',
            '--flat-playlist',
            '--print', '%(id)s|%(title)s|%(duration)s|%(uploader)s',
            f'ytsearch{max_results}:{term}'
        ]
        
        try:
            result = subprocess.run(
                cmd, 
                capture_output=True, 
                text=True, 
                timeout=300,
                check=True
            )
        except subprocess.TimeoutExpired:
            self.logger.warning(f"搜索超时: {term}")
            return []
        except subprocess.CalledProcessError as e:
            err_msg = e.stderr if e.stderr else str(e)
            self.logger.error(f"搜索失败: {err_msg}")
            return []
        
        videos = []
        for line in result.stdout.strip().split('\n'):
            if '|' not in line:
                continue
            parts = line.split('|')
            if len(parts) >= 4:
                videos.append(VideoInfo(
                    id=parts[0],
                    title=parts[1],
                    duration=parts[2] if parts[2] else '0',
                    uploader=parts[3]
                ))
        
        return videos


class VideoDeduplicator:
    """视频去重器"""
    
    def __init__(self, min_duration: int, logger: LogManager):
        self.min_duration = min_duration
        self.logger = logger
    
    def deduplicate(self, videos: List[VideoInfo]) -> List[VideoInfo]:
        """按日期去重"""
        self.logger.info("🧹 清洗和去重...")
        
        by_date: Dict[str, List[VideoInfo]] = defaultdict(list)
        for video in videos:
            date = DateExtractor.extract(video.title)
            if date and video.is_full_version(self.min_duration):
                video.date = date
                video.quality_score = video.calculate_quality_score()
                by_date[date].append(video)
        
        selected = []
        for date, candidates in sorted(by_date.items()):
            candidates.sort(key=lambda x: x.quality_score, reverse=True)
            best = candidates[0]
            selected.append(best)
        
        self.logger.info(f"✅ 去重后剩余 {len(selected)} 个视频")
        return selected


# ============ 音频处理器 ============

class AudioDownloader:
    """音频下载器"""
    
    def __init__(self, audio_quality: str, retry_count: int, logger: LogManager):
        self.audio_quality = audio_quality
        self.retry_count = retry_count
        self.logger = logger
    
    def download(self, video_id: str, output_path: str) -> bool:
        """下载音频"""
        cmd = [
            'yt-dlp',
            '-f', 'bestaudio/best',
            '--extract-audio',
            '--audio-format', 'mp3',
            '--audio-quality', self.audio_quality,
            '--output', output_path,
            '--no-warnings',
            f'https://youtube.com/watch?v={video_id}'
        ]
        
        for attempt in range(self.retry_count):
            try:
                result = subprocess.run(
                    cmd, 
                    capture_output=True, 
                    text=True, 
                    timeout=600,
                    check=True
                )
                return True
            except subprocess.TimeoutExpired:
                self.logger.warning(f"下载超时 (尝试 {attempt+1}/{self.retry_count})")
            except subprocess.CalledProcessError as e:
                err_msg = e.stderr if e.stderr else str(e)
                self.logger.warning(f"下载失败 (尝试 {attempt+1}/{self.retry_count}): {err_msg}")
            
            if attempt < self.retry_count - 1:
                time.sleep(5)
        
        return False


class Transcriber:
    """音频转录器"""
    
    def __init__(self, model_manager: ModelManager, config: WhisperConfig, logger: LogManager):
        self.model_manager = model_manager
        self.config = config
        self.logger = logger
    
    @staticmethod
    def format_timestamp(seconds: float) -> str:
        """格式化时间戳为 SRT 格式"""
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        millis = int((seconds % 1) * 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"
    
    def transcribe(self, audio_path: str, srt_path: str) -> Tuple[bool, float]:
        """转录音频为字幕"""
        model = self.model_manager.get_model()
        
        start_time = time.time()
        
        try:
            segments, info = model.transcribe(
                audio_path,
                beam_size=self.config.beam_size,
                best_of=self.config.best_of,
                language='zh',
                condition_on_previous_text=True,
            )
            
            # 写入 SRT
            with open(srt_path, 'w', encoding='utf-8') as f:
                for i, segment in enumerate(segments, 1):
                    start_ts = self.format_timestamp(segment.start)
                    end_ts = self.format_timestamp(segment.end)
                    text = segment.text.strip()
                    
                    f.write(f"{i}\n")
                    f.write(f"{start_ts} --> {end_ts}\n")
                    f.write(f"{text}\n\n")
            
            elapsed = time.time() - start_time
            return True, elapsed
            
        except Exception as e:
            self.logger.error(f"转录失败: {str(e)}")
            return False, 0.0


# ============ 主控制器 ============

class QiangqiangProcessor:
    """锵锵字幕处理器（主控制器）"""
    
    def __init__(self, config: Optional[DownloadConfig] = None):
        self.config = config or DownloadConfig()
        self.logger = LogManager(self.config.log_file)
        self.model_manager = ModelManager(self.config.whisper, self.logger)
        
        # 初始化组件
        self.video_searcher = VideoSearcher(self.logger)
        self.deduplicator = VideoDeduplicator(self.config.min_duration, self.logger)
        self.downloader = AudioDownloader(
            self.config.audio_quality, 
            self.config.retry_count, 
            self.logger
        )
        self.transcriber = Transcriber(
            self.model_manager, 
            self.config.whisper, 
            self.logger
        )
    
    def process_year(self, year: int, limit: Optional[int] = None) -> None:
        """处理一整年"""
        self.logger.info(f"\n{'='*70}")
        self.logger.info(f"📅 开始处理 {year} 年")
        self.logger.info(f"{'='*70}")
        
        year_dir = os.path.join(self.config.output_dir, str(year))
        os.makedirs(year_dir, exist_ok=True)
        
        # 加载或搜索视频
        videos = self._load_or_search_videos(year, year_dir)
        
        if limit:
            videos = videos[:limit]
            self.logger.info(f"\n🚀 开始处理前 {limit} 个视频 (测试模式)")
        else:
            self.logger.info(f"\n🚀 开始处理全部 {len(videos)} 个视频")
        
        # 预加载模型
        self.model_manager.get_model()
        
        # 处理视频
        stats = self._process_videos(videos, year_dir)
        
        # 输出统计
        self._print_stats(year, stats)
    
    def _load_or_search_videos(self, year: int, year_dir: str) -> List[VideoInfo]:
        """加载已有元数据或搜索视频"""
        metadata_path = os.path.join(year_dir, 'metadata.json')
        
        if os.path.exists(metadata_path):
            self.logger.info("📂 加载已有元数据...")
            with open(metadata_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return [VideoInfo(**v) for v in data]
        
        # 搜索并去重
        videos = self.video_searcher.search(year)
        videos = self.deduplicator.deduplicate(videos)
        
        # 保存元数据
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump([asdict(v) for v in videos], f, ensure_ascii=False, indent=2)
        
        return videos
    
    def _process_videos(self, videos: List[VideoInfo], year_dir: str) -> Dict:
        """批量处理视频"""
        stats = {'success': 0, 'skip': 0, 'fail': 0, 'total_size': 0.0, 'total_time': 0.0}
        
        for i, video in enumerate(videos, 1):
            result = self._process_single(video, year_dir)
            
            if result.success:
                if result.skipped:
                    stats['skip'] += 1
                else:
                    stats['success'] += 1
                    stats['total_size'] += result.audio_size_mb
                    stats['total_time'] += result.transcribe_time
            else:
                stats['fail'] += 1
            
            if i % 5 == 0 or i == len(videos):
                self.logger.info(
                    f"   📊 进度: [{i}/{len(videos)}] "
                    f"成功{stats['success']} 跳过{stats['skip']} 失败{stats['fail']}"
                )
        
        return stats
    
    def _process_single(self, video: VideoInfo, year_dir: str) -> ProcessingResult:
        """处理单个视频"""
        video_id = video.id
        date = video.date
        
        srt_path = os.path.join(year_dir, f"{date}_锵锵三人行.srt")
        if os.path.exists(srt_path):
            self.logger.info(f"[{date}] ⏭️  已存在，跳过")
            return ProcessingResult(success=True, skipped=True)
        
        self.logger.info(f"\n[{date}] {video.title[:50]}...")
        
        # 下载音频
        audio_path = os.path.join(year_dir, f"{date}.mp3")
        self.logger.info("   📥 下载音频...")
        
        if not self.downloader.download(video_id, audio_path):
            self.logger.error("   ❌ 下载失败")
            return ProcessingResult(success=False, error_message="下载失败")
        
        audio_size = os.path.getsize(audio_path) / (1024 * 1024)
        self.logger.info(f"   ✅ 音频: {audio_size:.1f}MB")
        
        # Whisper 转录
        self.logger.info("   🎙️  Whisper 转录...")
        success, transcribe_time = self.transcriber.transcribe(audio_path, srt_path)
        
        if not success:
            self.logger.error("   ❌ 转录失败")
            os.remove(audio_path)
            return ProcessingResult(
                success=False,
                audio_size_mb=audio_size,
                error_message="转录失败"
            )
        
        self.logger.info(f"   ✅ 转录完成: {transcribe_time:.1f}秒")
        
        # 清理音频
        os.remove(audio_path)
        
        return ProcessingResult(
            success=True,
            audio_size_mb=audio_size,
            transcribe_time=transcribe_time
        )
    
    def _print_stats(self, year: int, stats: Dict) -> None:
        """打印统计信息"""
        self.logger.info(f"\n✅ {year} 年完成: 成功{stats['success']} 跳过{stats['skip']} 失败{stats['fail']}")
        if stats['success'] > 0:
            avg_size = stats['total_size'] / stats['success']
            avg_time = stats['total_time'] / stats['success']
            self.logger.info(f"   平均: {avg_size:.1f}MB/集, {avg_time:.1f}秒/集")
        self.logger.info(f"{'='*70}\n")


# ============ 入口 ============

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='锵锵三人行字幕下载器')
    parser.add_argument('year', type=int, help='要处理的年份')
    parser.add_argument('--limit', type=int, help='只处理前 N 个（测试用）')
    parser.add_argument('--model', default='medium', help='Whisper 模型大小')
    
    args = parser.parse_args()
    
    # 创建配置
    config = DownloadConfig()
    config.whisper.model_size = args.model
    
    # 运行
    processor = QiangqiangProcessor(config)
    processor.process_year(args.year, limit=args.limit)
