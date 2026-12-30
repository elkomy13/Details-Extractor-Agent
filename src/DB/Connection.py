
from sqlalchemy import create_engine, URL, text


class Connection:
  


    def __init__(self):
        

        self.SERVER = r"Elkomy"  
        self.DATABASE = "OrientCollectionLiveLiveUsers"

        self.connection_url = URL.create(
            "mssql+pyodbc",
            host=self.SERVER,
            database=self.DATABASE,
            query={
                "driver": "ODBC Driver 17 for SQL Server",
                "trusted_connection": "yes",
                "TrustServerCertificate": "yes",
            },
        )

        self.engine = create_engine(
            self.connection_url,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
        )



        
       # inserts a new record into dbo.PolicyTransactionMapping
       # but only if the same combination of Policy_Code and TransactionNo doesn't already exist
       # :Policy_Code and :TransactionNo are named parameters are added by python



       #    INSERT INTO dbo.PolicyTransactionMapping (Policy_Code, TransactionNo)
       #    SELECT :Policy_Code, :TransactionN
       # Notice that we use SELECT instead of VALUES because we want to combine the insertion with a condition

        self.insert_query = """
                INSERT INTO dbo.PolicyTransactionMapping (Policy_Code, TransactionNo)
                SELECT :Policy_Code, :TransactionNo 
                WHERE NOT EXISTS (
                    SELECT 1 FROM dbo.PolicyTransactionMapping
                    WHERE Policy_Code = :Policy_Code
                    AND TransactionNo = :TransactionNo
                )
            """




        ## inner join query between cst table and policies to get the name and mobile number of the customers
        ## that belongs to this policy code

        self.cst_pol_query = """
                INSERT INTO PolicyCustomerMapping (
                    Customer_Id,
                    Policy_Code,
                    Name,
                    MobileNumber
                )
                SELECT
                    P.InsuredId,
                    P.Code,
                    C.Name,
                    C.MobileNumber
                FROM Policies AS P
                INNER JOIN Customers AS C
                    ON P.InsuredId = C.Id
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM PolicyCustomerMapping AS PCM
                    WHERE PCM.Policy_Code = P.Code
                );
            """





    def execute_query(self, query, params=None):
        """
        Execute SQL queries.

        - SELECT: Return results as a list of dictionaries.
        - INSERT / UPDATE / DELETE: Return affected rows.
        """
        with self.engine.begin() as connection:
            result = connection.execute(
                text(query),
                params or {}
            )

            if result.returns_rows:
                return result.mappings().all()

            return result.rowcount



    def execute_write(self,query, params=None):
        """
        Execute a write SQL query (INSERT, UPDATE, DELETE) and return the number of affected rows.
        """
        with self.engine.begin() as connection:
            result = connection.execute(
                text(query),
                params or {}
            )
            return result.rowcount

    def get_all_tables(self):
        """
        Get all tables in the connected database.
        """
        query = """
            SELECT TABLE_SCHEMA, TABLE_NAME
            FROM INFORMATION_SCHEMA.TABLES
            WHERE TABLE_TYPE = 'BASE TABLE'
        """
        return self.execute_query(query)


    def get_transaction_table(self):

        query = """
                select *from TransactionCollections
            """

        return self.execute_query(query)


    def get_description_col(self):
        query = """
            SELECT TransactionNo, Description
            FROM dbo.TransactionCollections
        """
        return self.execute_query(query)



    def get_all_pol(self):
        """
        from Policies Table
        """

        query="""
        select Code from Policies
        """
        return self.execute_query(query)



    def get_all_tran(self):
                
        query="""
        select  *from TransactionCollections
        """
        return self.execute_query(query)



    def executemany_update(self, query: str, data: list[dict]) -> int:
        """
        Execute a parameterized query for multiple records.
        """
        if not data:
            return 0

        with self.engine.begin() as connection:
            connection.execute(
                text(query),
                data
            )

        return len(data)

        



if __name__ == "__main__":

  conn=Connection()
  
  with conn.engine.connect() as connection:
      result = connection.execute(
          __import__("sqlalchemy").text("SELECT DB_NAME()")
      )
      print("Connected database:", result.scalar())


  trans = conn.get_transaction_table()




