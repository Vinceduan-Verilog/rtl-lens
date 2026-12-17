// Four work stations, with the lowest available ID selected first.
// Deliberate selector bug for the offline ownership example.
module pick_first(input logic [3:0] mask, output logic [1:0] winner);
    always_comb begin
        winner = 0;
        for (int i = 3; i >= 0; i--)
            if (mask[i]) winner = i;
    end
endmodule

module slots(input logic clk, rst_n, issue, finish,
             input logic [1:0] current, saved,
             output logic [1:0] chosen, output logic [3:0] busy);
    logic [3:0] available;

    always_comb begin
        available = ~busy;
        if (finish) available[current] = 1;
    end

    pick_first u_select(.mask(available), .winner(chosen));

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) busy <= '0;
        else begin
            if (finish) busy[saved] <= 0;
            if (issue) busy[chosen] <= 1;
        end
    end
endmodule
