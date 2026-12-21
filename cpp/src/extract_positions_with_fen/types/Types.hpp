
#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace chessdb {

using MysqlGameId = std::uint32_t;
using PlayerId = std::uint32_t;
using PositionHash = std::uint64_t;
using MovesBlob = std::vector<std::uint8_t>;

enum class GameResult : std::uint8_t {
  BlackWin = 0,
  Draw = 1,
  WhiteWin = 2,
  Unknown = 255
};

using DateCode = std::uint16_t;

constexpr DateCode UNKNOWN_DATE = 378;
constexpr std::uint32_t GAME_BATCH_SIZE = 250;

struct Game {
  MysqlGameId mysqlId{};
  std::uint16_t year{};
  DateCode dateCode{UNKNOWN_DATE};

  PlayerId whiteId{};
  PlayerId blackId{};

  GameResult result{GameResult::Unknown};
  MovesBlob moves;
};

struct ProcessedPosition {
  PositionHash zobrist{};
  std::string fen;
};

struct ProcessedGame {
  MysqlGameId mysqlId{};
  std::uint16_t year{};
  DateCode dateCode{UNKNOWN_DATE};
  PlayerId whiteId{};
  PlayerId blackId{};
  GameResult result{GameResult::Unknown};

  std::vector<ProcessedPosition> positions;
};

} // namespace chessdb
