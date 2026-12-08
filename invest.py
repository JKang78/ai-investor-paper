"""AI 투자 모델 실행. python invest.py --help"""
import argparse
from datetime import datetime
from pathlib import Path

from model import backtest, demo_market, load_csv
from paper import Broker, NY, run_service


def main():
    parser = argparse.ArgumentParser(description="미국 ETF 머신러닝 모의투자")
    commands = parser.add_subparsers(dest="command", required=True)
    test = commands.add_parser("backtest", help="합성 가격, CSV 또는 Alpaca 과거 시세로 검증")
    source = test.add_mutually_exclusive_group()
    source.add_argument("--csv", type=Path, help="date,symbol,open,close 형식")
    source.add_argument("--alpaca", action="store_true", help="모의계좌 키로 IEX 일봉 조회")
    test.add_argument("--output", type=Path, default=Path("backtest.csv"), help="결정 기록 CSV")
    service = commands.add_parser("paper", help="Alpaca 모의계좌 자동 주문 (계속 실행)")
    service.add_argument("--state", type=Path, default=Path("paper-state.sqlite3"), help="일별 판단 기록")
    args = parser.parse_args()
    try:
        if args.command == "paper":
            run_service(Broker(), args.state)
            return
        if args.csv:
            if args.csv.resolve() == args.output.resolve():
                parser.error("입력 CSV와 결과 CSV는 서로 다른 경로여야 합니다.")
            market = load_csv(args.csv)
            source_name = str(args.csv)
        elif args.alpaca:
            market = Broker().history(datetime.now(NY).date(), days=1000)
            source_name = "Alpaca IEX 과거 시세"
        else:
            market = demo_market()
            source_name = "합성 예시 가격 (기능 시연용)"
        print(source_name)
        for field, value in backtest(market, args.output).items():
            print(f"{field}: {value}")
        print(f"날짜별 판단·예측·자산: {args.output}")
    except KeyboardInterrupt:
        print("종료했습니다.")
    except (RuntimeError, ValueError, OSError) as err:
        parser.exit(1, f"실행 오류: {err}\n")


if __name__ == "__main__":
    main()
