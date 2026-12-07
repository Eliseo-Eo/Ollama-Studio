       >>SOURCE FORMAT FREE
identification division.
program-id. ejemplo-for.
data division.
working-storage section.
01 contador pic 9.
procedure division.
    perform varying contador from 1 by 1 until contador > 5
        display contador
    end-perform
    move 0 to return-code
    goback.
