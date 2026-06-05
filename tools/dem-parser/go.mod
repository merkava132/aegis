module aegis/dem-parser

go 1.21.4

require github.com/dotabuff/manta v1.4.7

require (
	github.com/davecgh/go-spew v1.1.0 // indirect
	github.com/golang/protobuf v1.5.2 // indirect
	github.com/golang/snappy v0.0.3 // indirect
	google.golang.org/protobuf v1.26.0 // indirect
)

// Aegis-vendored manta fork: tolerates locally-recorded replays whose
// game_dir lacks the "/dota_v<NNNN>/" tag that upstream's gameBuildRegexp
// requires. See ../manta-vendored/class.go for the diff.
replace github.com/dotabuff/manta => ../manta-vendored
