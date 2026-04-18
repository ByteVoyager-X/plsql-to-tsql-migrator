CREATE OR REPLACE PROCEDURE HR.GET_DEPT_HIERARCHY (
    p_root_dept_id IN NUMBER
) IS
    CURSOR dept_cursor IS
        SELECT department_id, department_name, parent_id, LEVEL as depth
        FROM HR.DEPARTMENTS
        START WITH department_id = p_root_dept_id
        CONNECT BY PRIOR department_id = parent_id
        ORDER SIBLINGS BY department_name;

    v_dept_rec  dept_cursor%ROWTYPE;
    v_indent    VARCHAR2(200);
BEGIN
    OPEN dept_cursor;
    LOOP
        FETCH dept_cursor INTO v_dept_rec;
        EXIT WHEN dept_cursor%NOTFOUND;

        v_indent := LPAD(' ', (v_dept_rec.depth - 1) * 2, ' ');
        DBMS_OUTPUT.PUT_LINE(v_indent || v_dept_rec.department_name ||
                             ' (ID: ' || TO_CHAR(v_dept_rec.department_id) || ')');
    END LOOP;
    CLOSE dept_cursor;
END GET_DEPT_HIERARCHY;
/
