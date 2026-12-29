"""Launch the local course report reviewer."""
import argparse
import os
from pathlib import Path

import uvicorn


def main():
    parser = argparse.ArgumentParser(description='课程设计报告格式审查与修复系统')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--deepseek-key-file', type=Path, help='DeepSeek 官方接口密钥文件路径')
    parser.add_argument('--model', help='模型名称，DeepSeek 默认 deepseek-flash')
    args = parser.parse_args()
    if args.deepseek_key_file:
        if not args.deepseek_key_file.is_file():
            parser.error('请检查密钥文件路径')
        os.environ['COURSE_DEEPSEEK_KEY_FILE'] = str(args.deepseek_key_file)
        os.environ['COURSE_MODEL'] = args.model or 'deepseek-flash'
        os.environ['COURSE_METHOD'] = 'function_calling'
    elif args.model:
        os.environ['COURSE_MODEL'] = args.model
    uvicorn.run('course_review.web:app', host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
